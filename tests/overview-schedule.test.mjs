import test from "node:test";
import assert from "node:assert/strict";
import { instructorLabel, meetingTime, overviewSchedule, overviewScheduleCoverage } from "../src/overviewSchedule.ts";

const offering = (classNumber, courseCode, overrides = {}) => ({
  classNumber, courseCode, sectionNumber: "01", component: "Lecture", days: "MW", times: "10:30 AM-11:45 AM",
  instructors: ["Grace Hopper"], mode: "In Person", location: "ENGR 101", dates: "", openSeats: 5, ...overrides,
});

test("overview schedule includes only selected sections and groups components by course", () => {
  const rows = overviewSchedule(["100", "101", "999"], [
    offering("100", "CMPE 131"),
    offering("101", "CMPE 131", { sectionNumber: "02", component: "Lab", days: "F", times: "1:00 PM-2:50 PM", instructors: ["Ada Lovelace"] }),
    offering("200", "MATH 30"),
    offering("100", "CMPE 131", { days: "duplicate" }),
  ]);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].courseCode, "CMPE 131");
  assert.deepEqual(rows[0].meetings.map(meeting => meeting.classNumber), ["101", "100"]);
  assert.deepEqual(rows[0].meetings.map(meeting => meeting.instructors), [["Ada Lovelace"], ["Grace Hopper"]]);
});

test("meeting labels preserve normal meeting times and handle TBA", () => {
  const normal = overviewSchedule(["100"], [offering("100", "CMPE 131")])[0].meetings[0];
  assert.equal(meetingTime(normal), "MW · 10:30 AM–11:45 AM");
  assert.equal(meetingTime({ ...normal, days: "TBA", times: "TBA" }), "Meeting time TBA");
});

test("hybrid source rows with embedded day tokens render a usable meeting label", () => {
  const hybrid = overviewSchedule(["100"], [offering("100", "CMPE 30", {
    mode: "Hybrid",
    days: "T / TBA",
    times: "T / 10:30AM-11:45AM / TBA / TBA",
    location: "ENG405 / HYBRID",
  })])[0].meetings[0];
  assert.equal(meetingTime(hybrid), "T · 10:30 AM–11:45 AM · Hybrid");
});

test("online sections render without requiring an in-person meeting time", () => {
  const asynchronous = overviewSchedule(["100"], [offering("100", "BIOL 10", {
    mode: "Fully Online", days: "TBA", times: "TBA", location: "ONLINE",
  })])[0].meetings[0];
  const synchronous = overviewSchedule(["101"], [offering("101", "ENGL 1A", {
    mode: "Fully Online", days: "MW", times: "09:00AM-10:15AM", location: "ONLINE",
  })])[0].meetings[0];
  assert.equal(meetingTime(asynchronous), "Meeting time TBA · Online");
  assert.equal(meetingTime(synchronous), "MW · 9:00 AM–10:15 AM · Online");
});

test("professor names are shown and missing/TBA instructors get a clear fallback", () => {
  assert.equal(instructorLabel({ instructors: ["Grace Hopper"] }), "Grace Hopper");
  assert.equal(instructorLabel({ instructors: ["Grace Hopper", "Ada Lovelace"] }), "Grace Hopper, Ada Lovelace");
  assert.equal(instructorLabel({ instructors: [] }), "Instructor TBA");
  assert.equal(instructorLabel({ instructors: ["TBA", "Staff"] }), "Instructor TBA");
});

test("overview schedule stays empty when no sections are selected or section data is unavailable", () => {
  assert.deepEqual(overviewSchedule([], [offering("100", "CMPE 131")]), []);
  assert.deepEqual(overviewSchedule(["100"], []), []);
  assert.deepEqual(overviewSchedule(["100"], [offering("200", "MATH 30")]), []);
});

test("schedule coverage distinguishes no selections from unavailable selected-section details", () => {
  const rows = overviewSchedule(["100"], [offering("100", "CMPE 131")]);
  assert.deepEqual(overviewScheduleCoverage([], []), { selectedCount: 0, unavailableCount: 0 });
  assert.deepEqual(overviewScheduleCoverage(["100", "101"], rows), { selectedCount: 2, unavailableCount: 1 });
  assert.deepEqual(overviewScheduleCoverage(["100", "100"], rows), { selectedCount: 1, unavailableCount: 0 });
});

