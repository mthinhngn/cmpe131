import { useEffect, useMemo, useState } from "react";
import { apiEndpoint } from "./api";
import { staticPreview } from "./static-preview";
import { SelectionMenu } from "./components/ui/selection-menu";

type Program = { slug: string; title: string; kind: string };
let directory: Promise<Program[]> | undefined;
async function requestPrograms() {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), 12000);
  try {
    const response = await fetch(apiEndpoint("bootstrap/programs"), { signal: controller.signal });
    if (!response.ok) throw Error("Could not load the SJSU major directory.");
    const programs = (await response.json()).programs as Program[];
    if (!Array.isArray(programs) || !programs.length) throw Error("No SJSU majors are available right now. Retry after the catalog service recovers.");
    return programs;
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw Error("The SJSU major directory took too long to load. Retry.");
    throw error;
  } finally { window.clearTimeout(timer); }
}
function loadPrograms() {
  if (staticPreview) return Promise.resolve([
    { slug: "computer-engineering", title: "Computer Engineering", kind: "bachelor" },
    { slug: "software-engineering", title: "Software Engineering", kind: "bachelor" },
  ]);
  return directory ??= requestPrograms().catch(error => { directory = undefined; throw error; });
}
const groups: Record<string, string> = { bachelor: "Bachelor’s degrees", master: "Master’s degrees", doctoral: "Doctoral degrees", combined: "Combined degrees" };
const majorKinds = new Set(Object.keys(groups));

/** Guests, setup and signed-in settings share one cached major directory. */
export function ProgramFields({ value, onChange, disabled = false, primaryLabel = "Current major", primaryHelp = "" }: {
  value: string; onChange: (slug: string) => void; disabled?: boolean; primaryLabel?: string; primaryHelp?: string;
}) {
  const [programs, setPrograms] = useState<Program[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    void loadPrograms()
      .then(data => { if (active) setPrograms(data); })
      .catch(e => { if (active) setError(e instanceof Error ? e.message : "Could not load the SJSU major directory."); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [attempt]);
  const majors = useMemo(() => Object.keys(groups).flatMap(kind => programs.filter(p => p.kind === kind && majorKinds.has(p.kind))), [programs]);
  return <div className="acct-program-fields">
    <div className="acct-field"><span>{primaryLabel}</span><SelectionMenu searchable label={primaryLabel} options={majors} groups={groups} value={value} onChange={onChange} placeholder="Select your major" disabled={disabled || !majors.length} />{primaryHelp && <small className="acct-field-help">{primaryHelp}</small>}</div>
    {loading && <p role="status" className="acct-muted">Loading SJSU majors…</p>}
    {!loading && error && <p role="alert" className="acct-error">{error} <button type="button" className="acct-btn acct-btn-ghost" onClick={() => setAttempt(n => n + 1)}>Retry</button></p>}
  </div>;
}
