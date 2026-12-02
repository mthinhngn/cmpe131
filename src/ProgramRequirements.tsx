import { useState } from "react";
import { useCatalog } from "./CatalogContext";

export function ProgramRequirements() {
  const { catalog } = useCatalog();
  const [open, setOpen] = useState(false);
  const major = catalog.selectedPrograms?.[0];
  const majorUrl = major?.sourceUrl || catalog.programUrl || catalog.sourceUrl;
  return <section className="program-requirements" aria-label="Selected major requirements">
    {catalog.sequenceKind === "draft" && <p className="program-draft"><strong>Draft semester sequence</strong> · This major uses a planning sequence rather than an official term-by-term roadmap. Confirm prerequisites, availability, repeat-course credit, and your final sequence with your advisor.</p>}
    <details onToggle={event => setOpen(event.currentTarget.open)}><summary>Official major requirements</summary>{open && <div className="program-requirement-evidence">
      {majorUrl && <p><a href={majorUrl} target="_blank" rel="noreferrer">{major?.title ? `${major.title} · Official catalog ↗` : "Official major page"}</a></p>}
      {catalog.requirementEvidence?.length ? catalog.requirementEvidence.map((s, i) => <section key={`${s.program}-${i}`}><h3>{s.title}</h3><p>{s.text}</p></section>) : catalog.requirementGroups.map(g => <section key={g.id}><h3>{g.title}</h3><p>{g.description}</p><ul>{g.items.map(i => <li key={i.id}>{i.courseId ? catalog.courses.find(c => c.id === i.courseId)?.code : i.label}{i.description ? ` · ${i.description}` : ""}</li>)}</ul></section>)}
    </div>}</details>
  </section>;
}
