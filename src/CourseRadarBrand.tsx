import "./course-radar-brand.css";

/** Shared CourseRadar identity: one radar mark and wordmark on every product surface. */
export function CourseRadarBrand() {
  return <a className="cr-header-brand" href="/" aria-label="CourseRadar home">
    <img className="cr-header-brand-mark" src="/radar-sweep.svg" width={24} height={24} alt="" />
    <span className="cr-header-brand-name">Course<span className="cr-header-brand-light">Radar</span></span>
  </a>;
}
