import test from "node:test";
import assert from "node:assert/strict";
import { PlanningStore } from "../src/planning-engine";
import { applyAgentAction } from "../src/agent-action";
import type { ProgramCatalog } from "../src/course-types";

const program = "computer-engineering";
const catalog = {
  courses: [{ id: "a", code: "CMPE 131" }, { id: "b", code: "CMPE 142" }],
  requirementGroups: Array(8).fill({}), offerings: [], catalogYear: "2026-2027",
} as ProgramCatalog;

function setup(kind: string) {
  const store = new PlanningStore(program, catalog);
  store.setPlan("b", 7, "in-progress");
  if (!["add_course_to_plan", "open_course"].includes(kind)) store.setPlan("a", 6);
  const metadata = {
    action_id: "synthetic-action", tool_call_id: "synthetic-tool", program_id: program,
    expected_revision: JSON.stringify({ workspace_revision: store.getState().revision }),
  };
  const action = { ...metadata, kind, course_id: "a", course_code: "CMPE 131",
    semester_slot: 5, previous_semester_slot: 6, previous_status: "planned" };
  if (kind === "swap" || kind === "replace") {
    if (kind === "replace") store.removePlan("b");
    return { store, action: { ...metadata, kind: "apply_plan_changes", operation: kind,
      expected_revision: JSON.stringify({ workspace_revision: store.getState().revision }),
      changes: [
        { ...action, kind: kind === "swap" ? "move_course_in_plan" : "remove_course_from_plan", semester_slot: 7 },
        { ...metadata, kind: kind === "swap" ? "move_course_in_plan" : "add_course_to_plan",
          course_id: "b", course_code: "CMPE 142", semester_slot: 6,
          previous_semester_slot: 7, previous_status: "in-progress" },
      ] } };
  }
  return { store, action };
}

for (const kind of ["open_course", "add_course_to_plan", "move_course_in_plan",
  "remove_course_from_plan", "mark_course_completed", "swap", "replace"]) {
  for (const fault of ["stale revision", "browser not fresh", "wrong program"]) {
    test(`${kind}: ${fault} rejects without changing any state`, () => {
      const { store, action } = setup(kind);
      if (fault === "stale revision") action.expected_revision = JSON.stringify({ workspace_revision: store.getState().revision - 1 });
      if (fault === "wrong program") action.program_id = "software-engineering";
      const before = structuredClone(store.getState());
      assert.throws(() => applyAgentAction(store, { action, browserFresh: fault !== "browser not fresh" }), /No action was applied/);
      assert.deepEqual(store.getState(), before);
    });
  }

  test(`${kind}: fresh matching context applies the intended change`, () => {
    const { store, action } = setup(kind);
    const revision = store.getState().revision;
    applyAgentAction(store, { action, browserFresh: true });
    if (kind === "open_course") assert.equal(store.getState().views[program].selectedCourseId, "a");
    else if (kind === "mark_course_completed") assert.deepEqual(store.getState().completed, ["a"]);
    else if (kind === "remove_course_from_plan") assert.equal(store.plans.a, undefined);
    else if (kind === "swap") {
      assert.deepEqual(store.plans.a, { semester: 7, status: "planned" });
      assert.deepEqual(store.plans.b, { semester: 6, status: "in-progress" });
    } else if (kind === "replace") {
      assert.equal(store.plans.a, undefined);
      assert.deepEqual(store.plans.b, { semester: 6, status: "planned" });
    } else assert.deepEqual(store.plans.a, { semester: 5, status: "planned" });
    assert.equal(store.getState().revision, revision + (kind === "open_course" ? 0 : 1));
  });
}
