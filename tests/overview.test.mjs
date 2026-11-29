import test from "node:test";
import assert from "node:assert/strict";
import { overviewData, requiredProgramUnits } from "../src/overviewData.ts";

const course = (id, units, recommendedSemester = 1) => ({ id, units, recommendedSemester, code: id });
const catalog = {
  courses: [course("A", 4), course("B", 3, 2), course("C", 2), course("outside-program", 9)],
  requirementGroups: [{ items: [{ courseId: "A" }, { courseId: "A" }, { courseId: "B" }, { courseId: "C" }, { label: "Elective choice" }] }],
};

test("new overview does not invent completion or enrollment", () => {
  const result = overviewData(catalog, new Set(), {});
  assert.equal(result.percent, 0);
  assert.equal(result.activeUnits, 0);
  assert.equal(result.completedUnits, 0);
  assert.equal(result.required.length, 3);
  assert.equal(result.requiredUnits, 9);
  assert.equal(result.coreUnits, 9);
  assert.deepEqual(result.upcoming.map(course => course.id), ["A", "C", "B"]);
});

test("degree progress is completed units divided by required units", () => {
  const result = overviewData(catalog, new Set(["A", "outside-program"]), {
    A: { semester: 1, status: "planned" }, B: { semester: 2, status: "in-progress" },
    "outside-program": { semester: 1, status: "planned" },
  });
  assert.equal(result.percent, 44);
  assert.equal(result.completedUnits, 4);
  assert.equal(result.activeUnits, 3);
  assert.deepEqual(result.upcoming.map(course => course.id), ["C"]);
});

test("unresolved requirement choices contribute their recorded units", () => {
  const withChoice = {
    ...catalog,
    requirementGroups: [{ items: [{ courseId: "A" }, { courseId: "B" }, { label: "Technical elective", description: "Choose 3 units from approved electives" }] }],
  };
  assert.equal(requiredProgramUnits(withChoice), 10);
  assert.equal(overviewData(withChoice, new Set(["A"]), {}).percent, 40);
});

test("empty program has finite zero progress", () => {
  assert.equal(overviewData({ courses: [], requirementGroups: [] }, new Set(), {}).percent, 0);
});

test("progress reaches 100 percent only when all recorded units are completed", () => {
  const result = overviewData(catalog, new Set(["A", "B", "C"]), {});
  assert.equal(result.completed.length, 3);
  assert.equal(result.required.length, 3);
  assert.equal(result.percent, 100);
});

test("additional minor or certificate requirements do not change primary-major progress", () => {
  const withAdditional = {
    ...catalog,
    courses: [...catalog.courses, course("MINOR-A", 3)],
    requirementGroups: [
      ...catalog.requirementGroups,
      { id: "additional-1", items: [{ courseId: "MINOR-A" }, { label: "Minor choice", description: "Choose 2 units" }] },
    ],
  };
  const result = overviewData(withAdditional, new Set(["A", "B", "C", "MINOR-A"]), {});
  assert.equal(result.requiredUnits, 9);
  assert.deepEqual(result.required.map(course => course.id), ["A", "B", "C"]);
  assert.equal(result.completedUnits, 9);
  assert.equal(result.percent, 100);
});



test("alternative course pairs count once toward required and completed units", () => {
  const alternativeCatalog = {
    courses: [course("BASE", 4), course("ALT-A", 3), course("ALT-B", 3)],
    requirementGroups: [{ id: "major", items: [
      { id: "base", type: "course", courseId: "BASE" },
      { id: "alt-a", type: "course", courseId: "ALT-A", description: "Choose ONE: ALT-A OR ALT-B (3 units total)." },
      { id: "alt-b", type: "course", courseId: "ALT-B", description: "Choose ONE: ALT-A OR ALT-B (3 units total)." },
    ] }],
  };
  assert.equal(requiredProgramUnits(alternativeCatalog), 7);
  assert.equal(overviewData(alternativeCatalog, new Set(["ALT-A"]), {}).completedUnits, 3);
  assert.equal(overviewData(alternativeCatalog, new Set(["ALT-A", "ALT-B"]), {}).completedUnits, 3);
});
