import "./course-radar-brand.css";

/** Shared CourseRadar identity: one radar mark and wordmark on every product surface. */
export function CourseRadarBrand() {
  return <a className="cr-header-brand" href="/" aria-label="CourseRadar home">
    <svg className="cr-header-brand-mark" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <circle cx="12" cy="12" r="9.5" />
      <circle cx="12" cy="12" r="5" />
      <path d="M12 12 18.6 5.4" strokeLinecap="round" />
      <circle className="cr-header-brand-blip" cx="12" cy="12" r="1.65" stroke="none" />
    </svg>
    <span className="cr-header-brand-name">Course<span className="cr-header-brand-light">Radar</span></span>
  </a>;
}
