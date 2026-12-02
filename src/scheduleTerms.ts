import type { CourseOffering } from "./types";
import type { PlanSlot } from "./academicProfile";

export function nextRegularTerm(term: string): string {
  const [season, year] = term.split("-");
  return season === "fall" ? `spring-${Number(year) + 1}` : `fall-${year}`;
}
export function termName(term: string): string {
  const [season, year] = term.split("-");
  return `${season[0].toUpperCase()}${season.slice(1)} ${year}`;
}

export function scheduleSourceDate(date: string) {
  return new Date(date).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
}
export function termForSlot(mapping: Record<string, number>, slot: PlanSlot | undefined): string | undefined {
  return typeof slot === "string" ? slot : Object.keys(mapping).find(term => mapping[term] === slot);
}
export function canSyncScheduleTerm(term: string | undefined, verifiedTerms: readonly string[], importedTerms: readonly string[]) {
  return !!term && (verifiedTerms.includes(term) || importedTerms.includes(term));
}
export function scheduleScope(program: string, catalogYear: string, term: string) {
  return `${program}:${catalogYear}:${term}`;
}
export function requiredComponents(offerings: CourseOffering[]) {
  return [...new Set(offerings.map(o => o.component))];
}
