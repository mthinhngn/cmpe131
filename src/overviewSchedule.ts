import type { CourseOffering } from "./types";

export type OverviewScheduleMeeting = {
  classNumber: string;
  component: string;
  sectionNumber: string;
  days: string;
  times: string;
  mode: string;
  location: string;
  instructors: string[];
};

export type OverviewScheduleRow = {
  courseCode: string;
  meetings: OverviewScheduleMeeting[];
};

const UNKNOWN_INSTRUCTOR = /^(?:staff|tba|tbd|to be announced|not announced)$/i;

/** Builds the compact Overview schedule from the section IDs the user actually selected. */
export function overviewSchedule(selectedClassNumbers: string[], offerings: CourseOffering[]): OverviewScheduleRow[] {
  const selected = new Set(selectedClassNumbers);
  if (!selected.size) return [];
  const byClass = new Map<string, CourseOffering>();
  for (const offering of offerings) if (selected.has(offering.classNumber) && !byClass.has(offering.classNumber)) byClass.set(offering.classNumber, offering);
  const grouped = new Map<string, OverviewScheduleMeeting[]>();
  for (const offering of byClass.values()) {
    const meetings = grouped.get(offering.courseCode) ?? [];
    meetings.push({
      classNumber: offering.classNumber,
      component: offering.component,
      sectionNumber: offering.sectionNumber,
      days: offering.days,
      times: offering.times,
      mode: offering.mode,
      location: offering.location,
      instructors: offering.instructors ?? [],
    });
    grouped.set(offering.courseCode, meetings);
  }
  return [...grouped.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([courseCode, meetings]) => ({
    courseCode,
    meetings: meetings.sort((a, b) => a.component.localeCompare(b.component) || a.sectionNumber.localeCompare(b.sectionNumber, undefined, { numeric: true })),
  }));
}


export function overviewScheduleCoverage(selectedClassNumbers: string[], rows: OverviewScheduleRow[]) {
  const selected = new Set(selectedClassNumbers.filter(Boolean));
  const loaded = new Set(rows.flatMap(row => row.meetings.map(meeting => meeting.classNumber)));
  return {
    selectedCount: selected.size,
    unavailableCount: [...selected].filter(classNumber => !loaded.has(classNumber)).length,
  };
}

function deliveryLabel(mode: string) {
  if (/online/i.test(mode)) return "Online";
  if (/hybrid/i.test(mode)) return "Hybrid";
  return "";
}

const TIME_RANGE = /^(\d{1,2}):(\d{2})\s*(AM|PM)\s*-\s*(\d{1,2}):(\d{2})\s*(AM|PM)$/i;
const DAY_TOKEN = /^[MTWRFSU]+$/i;
const splitSource = (value: string) => value.split(/\s*\/\s*/).map(part => part.trim()).filter(Boolean);

function displayClock(hourValue: string, minuteValue: string, meridiem: string) {
  return `${Number(hourValue)}:${minuteValue} ${meridiem.toUpperCase()}`;
}

function parsedMeetingLabel(daysSource: string, timesSource: string) {
  const timeParts = splitSource(timesSource);
  const ranges = timeParts.flatMap(part => {
    const match = part.match(TIME_RANGE);
    return match ? [{ start: displayClock(match[1], match[2], match[3]), end: displayClock(match[4], match[5], match[6]) }] : [];
  });
  if (!ranges.length) return "";

  const embeddedDays = timeParts.filter(part => DAY_TOKEN.test(part));
  const dayParts = embeddedDays.length ? embeddedDays : splitSource(daysSource).filter(part => DAY_TOKEN.test(part));
  if (!dayParts.length) return "";

  return ranges.map((range, index) => `${dayParts[Math.min(index, dayParts.length - 1)].toUpperCase()} · ${range.start}–${range.end}`).join("; ");
}

/** Human-readable meeting label that tolerates hybrid source rows and online/TBA meetings. */
export function meetingTime(meeting: OverviewScheduleMeeting) {
  const delivery = deliveryLabel(meeting.mode);
  const parsed = parsedMeetingLabel(meeting.days ?? "", meeting.times ?? "");
  if (parsed) return delivery ? `${parsed} · ${delivery}` : parsed;

  const rawDays = meeting.days?.trim();
  const rawTimes = meeting.times?.trim();
  const days = rawDays && !/^(?:TBA|TBD|ARR)$/i.test(rawDays) ? rawDays : "";
  const times = rawTimes && !/^(?:TBA|TBD|ARR)$/i.test(rawTimes) ? rawTimes : "";
  const schedule = days && times ? `${days} · ${times}` : days || times || "Meeting time TBA";
  return delivery ? `${schedule} · ${delivery}` : schedule;
}

export function instructorLabel(meeting: Pick<OverviewScheduleMeeting, "instructors">) {
  const names = (meeting.instructors ?? []).map(name => name.trim()).filter(name => name && !UNKNOWN_INSTRUCTOR.test(name));
  return names.length ? names.join(", ") : "Instructor TBA";
}
