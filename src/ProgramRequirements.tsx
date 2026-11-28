import { useState } from "react";
import { useCatalog } from "./CatalogContext";

const kindLabel = (kind: string) => kind === "minor" ? "Minor" : kind === "certificate" ? "Certificate" : "Primary program";

export function ProgramRequirements() {
  const { catalog } = useCatalog();
  const [open, setOpen] = useState(false);
  const programs = catalog.selectedPrograms ?? [];
  const additional = programs.slice(1);
  const programUrl = catalog.programUrl || catalog.sourceUrl;
  return <section className="program-requirements" aria-label="Selected program requirements">
    {programs.length > 1 && <div className="program-set" aria-label="Programs included in this plan">
      <div className="program-set-list">{programs.map((program, index) => <span key={program.slug} className={index === 0 ? "is-primary" : "is-additional"}><small>{index === 0 ? "Current major" : kindLabel(program.kind)}</small><strong>{program.title}</strong></span>)}</div>
      <p><strong>Combined planning view.</strong> CourseRadar includes the recorded requirements for the additional program{additional.length === 1 ? "" : "s"}, but it does not automatically verify shared/double-counted credit or advisor approval. Confirm those rules with your advisor.</p>
    </div>}
    {catalog.sequenceKind === "draft" && <p className="program-draft"><strong>Draft semester sequence</strong> · {additional.length > 0
      ? "Additional-program requirements are placed after the primary roadmap for planning only. Confirm prerequisites, availability, repeat-course credit, shared-credit rules, and your final sequence with your advisor."
      : "This program uses a planning sequence rather than an official term-by-term roadmap. Confirm prerequisites, availability, repeat-course credit, and your final sequence with your advisor."}</p>}
    <details onToggle={event => setOpen(event.currentTarget.open)}><summary>Official program requirements</summary>{open && <div className="program-requirement-evidence">
      {programs.length ? programs.map(p => <p key={p.slug}><a href={p.sourceUrl} target="_blank" rel="noreferrer">{p.title} · Official catalog ↗</a></p>)
        : programUrl && <p><a href={programUrl} target="_blank" rel="noreferrer">Official program page</a></p>}
      {catalog.requirementEvidence?.length ? catalog.requirementEvidence.map((s, i) => <section key={`${s.program}-${i}`}><h3>{programs.length > 1 ? `${s.program} · ` : ""}{s.title}</h3><p>{s.text}</p></section>) : catalog.requirementGroups.map(g => <section key={g.id}><h3>{g.title}</h3><p>{g.description}</p><ul>{g.items.map(i => <li key={i.id}>{i.courseId ? catalog.courses.find(c => c.id === i.courseId)?.code : i.label}{i.description ? ` · ${i.description}` : ""}</li>)}</ul></section>)}
    </div>}</details>
  </section>;
}
