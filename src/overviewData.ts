import type { ProgramCatalog, RequirementItem } from "./types";

export function requirementItemUnits(item: RequirementItem) {
  const text = `${item.label ?? ""} ${item.description ?? ""}`;
  return Number(text.match(/(\d+(?:\.\d+)?)\s*(?:[-–]\s*\d+(?:\.\d+)?\s*)?units?/i)?.[1] ?? 0);
}

const primaryRequirementGroups = (catalog: ProgramCatalog) => catalog.requirementGroups.filter(group => !group.id?.startsWith("additional-"));
const normalizedChoiceText = (item: RequirementItem) => (item.description ?? "").trim().replace(/\s+/g, " ").toLowerCase();
const isExplicitChoice = (item: RequirementItem) => item.type === "course" && !!item.courseId && /\bchoose\s+(?:one|1)\b|\bone\s+of\b/i.test(item.description ?? "");

export type ProgramUnitRequirement = {
  key: string;
  courseIds: string[];
  units: number;
  label: string;
};

/** Logical primary-major requirements used for unit progress. Alternative courses count as one requirement. */
export function programUnitRequirements(catalog: ProgramCatalog): ProgramUnitRequirement[] {
  const courses = new Map(catalog.courses.map(course => [course.id, course]));
  const seenNamedCourses = new Set<string>();
  const result: ProgramUnitRequirement[] = [];

  for (const group of primaryRequirementGroups(catalog)) {
    const explicitChoices = new Map<string, RequirementItem[]>();
    for (const item of group.items) {
      if (isExplicitChoice(item)) {
        const key = normalizedChoiceText(item);
        const list = explicitChoices.get(key) ?? [];
        list.push(item);
        explicitChoices.set(key, list);
        continue;
      }

      if (item.type === "placeholder" || !item.courseId) {
        const selectedCourse = item.courseId ? courses.get(item.courseId) : undefined;
        const units = requirementItemUnits(item) || selectedCourse?.units || 0;
        result.push({ key: `${group.id}:${item.id}`, courseIds: item.courseId ? [item.courseId] : [], units, label: item.label ?? "Requirement choice" });
        continue;
      }

      if (!item.courseId || seenNamedCourses.has(item.courseId)) continue;
      seenNamedCourses.add(item.courseId);
      const course = courses.get(item.courseId);
      result.push({ key: `${group.id}:${item.id}`, courseIds: [item.courseId], units: course?.units ?? 0, label: item.label ?? course?.code ?? "Required course" });
    }

    for (const [choiceText, items] of explicitChoices) {
      const courseIds = [...new Set(items.flatMap(item => item.courseId ? [item.courseId] : []))];
      if (!courseIds.length) continue;
      const units = requirementItemUnits(items[0]) || Math.max(0, ...courseIds.map(id => courses.get(id)?.units ?? 0));
      result.push({ key: `${group.id}:choice:${choiceText}`, courseIds, units, label: items[0].label ?? items[0].description ?? "Requirement choice" });
    }
  }
  return result;
}

/** Total units required by the primary major, excluding additional minor/certificate groups. */
export function requiredProgramUnits(catalog: ProgramCatalog) {
  return programUnitRequirements(catalog).reduce((sum, requirement) => sum + requirement.units, 0);
}

export function overviewData(catalog: ProgramCatalog, taken: Set<string>, plans: Record<string, { semester: number | string; status: "planned" | "in-progress" }>) {
  const unitRequirements = programUnitRequirements(catalog);
  const requiredIds = new Set(unitRequirements.flatMap(requirement => requirement.courseIds));
  const required = catalog.courses.filter(course => requiredIds.has(course.id));
  const completed = required.filter(course => taken.has(course.id));
  const active = required.filter(course => !taken.has(course.id) && plans[course.id]);
  const upcoming = required.filter(course => !taken.has(course.id) && !plans[course.id])
    .sort((a, b) => a.recommendedSemester - b.recommendedSemester || a.code.localeCompare(b.code));
  const completedUnits = unitRequirements.reduce((sum, requirement) => sum + (requirement.courseIds.some(id => taken.has(id)) ? requirement.units : 0), 0);
  const activeUnits = unitRequirements.reduce((sum, requirement) => sum + (!requirement.courseIds.some(id => taken.has(id)) && requirement.courseIds.some(id => plans[id]) ? requirement.units : 0), 0);
  const requiredUnits = unitRequirements.reduce((sum, requirement) => sum + requirement.units, 0);
  return { required, completed, active, upcoming, completedUnits, activeUnits, requiredUnits, coreUnits: requiredUnits, unitRequirements,
    percent: requiredUnits ? Math.min(100, Math.round(completedUnits / requiredUnits * 100)) : 0 };
}
