import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { applyAgentAction } from "../src/agent-action";
import type { ProgramCatalog } from "../src/course-types";
import { PlanningStore } from "../src/planning-engine";

const program = "computer-engineering";
const courseId = "cmpe-131";
const catalog: ProgramCatalog = {
  name: "Computer Engineering",
  abbreviation: "CMPE",
  catalogYear: "2026-2027",
  dataVersion: "fixture",
  dataStatus: "reviewed",
  lastVerifiedAt: "2026-12-01",
  sourceUrl: "",
  programUrl: "",
  currentTerm: { id: "fall-2026", name: "Fall 2026", sourceUrl: "", fetchedAt: "2026-12-01" },
  offerings: [],
  requirementGroups: [],
  courses: [{
    id: courseId, code: "CMPE 131", title: "Software Engineering I", description: "",
    units: 3, recommendedSemester: 3, prerequisiteCourseIds: [], corequisiteCourseIds: [], sourceUrl: "",
  }],
};

function planningStore() {
  const store = new PlanningStore(program, catalog);
  store.restore({ ...store.getState(), counts: { [program]: 8 }, startingTerms: { [program]: "fall-2025" } });
  store.setPlan(courseId, 3, "in-progress");
  return store;
}

const emittedMove = {
  kind: "move_course_in_plan",
  course_id: courseId,
  course_code: "CMPE 131",
  program_id: program,
  expected_revision: JSON.stringify({ workspace_revision: 1 }),
  action_id: "fixture-action",
  tool_call_id: "fixture-tool-call",
  previous_semester_slot: 3,
  previous_status: "in-progress",
  source_semester_slot: null,
  semester_slot: 4,
  target_term: { season: "spring", year: 2027 },
};

test("applies Course Action's move and preserves in-progress status", () => {
  const store = planningStore();
  const capture = process.env.COURSE_RADAR_TEST_AGENT_ACTION;
  const action = capture ? JSON.parse(readFileSync(capture, "utf8")) : emittedMove;
  assert.deepEqual({ ...action, action_id: emittedMove.action_id, tool_call_id: emittedMove.tool_call_id }, emittedMove);

  applyAgentAction(store, { action, browserFresh: true });

  assert.deepEqual(store.plans, { [courseId]: { semester: 4, status: "in-progress" } });
  assert.equal(store.getState().revision, 2);
  assert.deepEqual(store.getState().completed, []);
});

test("rejects a plain add for a course already planned elsewhere", () => {
  const store = planningStore();
  const before = structuredClone(store.getState());
  const action = { ...emittedMove, kind: "add_course_to_plan" };

  assert.throws(() => applyAgentAction(store, { action, browserFresh: true }), /already planned in another semester/);
  assert.deepEqual(store.getState(), before);
});

test("rejects a move if the workspace revision changed after verification", () => {
  const store = planningStore();
  store.setPlan(courseId, 5, "in-progress");
  const before = structuredClone(store.getState());

  assert.throws(() => applyAgentAction(store, { action: emittedMove, browserFresh: true }), /saved plan changed/);
  assert.deepEqual(store.getState(), before);
});

test("rejects a move if the source placement differs even with a fresh revision", () => {
  const store = planningStore();
  store.setPlan(courseId, 5, "in-progress");
  const before = structuredClone(store.getState());
  const action = { ...emittedMove, expected_revision: JSON.stringify({ workspace_revision: before.revision }) };

  assert.throws(() => applyAgentAction(store, { action, browserFresh: true }), /expected source semester/);
  assert.deepEqual(store.getState(), before);
});
