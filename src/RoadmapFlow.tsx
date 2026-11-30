import { memo, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { Background, BackgroundVariant, Handle, MarkerType, NodeToolbar, Position, ReactFlow, useNodesState, type Edge, type ReactFlowInstance, type Node, type NodeProps } from "@xyflow/react";
import { RoadmapCourseActions, RoadmapRequirementPicker } from "./RoadmapCourseActions";
import { clearRoadmapCompletionError, useRoadmapCompletionError } from "./roadmapCompletion";

import { getHighlightedPath, type GraphEdge } from "./prerequisiteGraph";
import { roadmapStatusLabels, type RoadmapStatus } from "./roadmapStatus";
import { subjectTone } from "./courseSubject";
import "@xyflow/react/dist/style.css";
import "./roadmap-flow.css";

type FlowCourse = { id: string; requirementId?: string; done?: boolean; plannerCategory?: string; code: string; title: string; term: string; status: string; x: number; y: number; prerequisites: string[]; prerequisiteOptions?: string[]; corequisites?: string[]; corequisiteOptions?: string[]; credits: number; detail?: string; sourceUrl?: string };
type Row = { year: string; term: string; count: number; credits: number; y: number };
type CourseNodeData = { course: FlowCourse; focused: boolean; related: boolean; shaded: boolean };
type CourseNode = Node<CourseNodeData, "course">;
type SemesterNode = Node<{ row: Row }, "semester">;
type RoadmapNode = CourseNode | SemesterNode;

const courseHandles = <>
  <Handle id="prerequisite-target" type="target" position={Position.Top} isConnectable={false} />
  <Handle id="corequisite-left-source" type="source" position={Position.Left} isConnectable={false} />
  <Handle id="corequisite-right-source" type="source" position={Position.Right} isConnectable={false} />
  <Handle id="corequisite-left-target" type="target" position={Position.Left} isConnectable={false} />
  <Handle id="corequisite-right-target" type="target" position={Position.Right} isConnectable={false} />
</>;
const bottomHandle = <Handle id="prerequisite-source" type="source" position={Position.Bottom} isConnectable={false} />;
const courseGrid = <Background variant={BackgroundVariant.Lines} gap={26} color="#e3ebf3" />;

const CourseContent = memo(function CourseContent({ course }: { course: FlowCourse }) {
  return <>
    <header><strong title={course.code}>{course.code}</strong><span>{course.credits} u</span></header>
    <p>{course.title}</p>
    <footer><i />{course.done ? "Completed" : roadmapStatusLabels[course.status as RoadmapStatus] ?? "Check requirements"}</footer>
  </>;
});

const CourseCard = memo(function CourseCard({ data }: NodeProps<CourseNode>) {
  const { course, focused, related, shaded } = data;
  const tone = course.plannerCategory ? { "--c": `var(--s-${course.plannerCategory})`, "--c-ink": course.plannerCategory === "writing" ? "#fff" : "#000" } as CSSProperties : subjectTone(course.status === "choice" ? "" : course.code);
  return <article style={tone} className={`rf-course-card${focused ? " is-focused" : ""}${related ? " is-related" : ""}${shaded ? " is-shaded" : ""}${course.status === "choice" ? " is-choice" : ""}${course.done ? " is-done" : ""}`}>
    {courseHandles}<CourseContent course={course} />{bottomHandle}
  </article>;
}, (previous, next) => previous.data.course === next.data.course
  && previous.data.focused === next.data.focused
  && previous.data.related === next.data.related
  && previous.data.shaded === next.data.shaded);

const SemesterLabel = memo(function SemesterLabel({ data }: NodeProps<SemesterNode>) {
  return <div className="rf-semester-label"><small>{data.row.year}</small><strong>{data.row.term}</strong><span>{data.row.credits} units</span></div>;
});

const nodeTypes = { course: CourseCard, semester: SemesterLabel };

export default function RoadmapFlow({ courses, rows, selectedId, query, onSelect }: { courses: FlowCourse[]; rows: Row[]; selectedId: string; query: string; onSelect: (id: string) => void }) {
  const shellRef = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const [flow, setFlow] = useState<ReactFlowInstance<RoadmapNode> | null>(null);
  useEffect(() => {
    const shell = shellRef.current;
    if (!shell) return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(shell);
    return () => observer.disconnect();
  }, []);
  const graphWidth = Math.max(140, ...courses.map(course => 156 + ((course.x - 140) / 165) * 192 + 164));
  const graphBottom = Math.max(120, ...courses.map(course => ((course.y - 65) / 178) * 186 + 120));
  const compact = width > 0 && width <= 760;
  const minimumReadableZoom = compact ? .68 : .1;
  const zoom = Math.min(1.8, Math.max(minimumReadableZoom, (width - 40) / graphWidth));
  const canvasHeight = Math.ceil(56 + graphBottom * zoom + 24);
  useEffect(() => {
    if (width && flow) void flow.setViewport({ x: 20, y: 56 - 32 * zoom, zoom });
  }, [flow, width, zoom]);
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  const completionError = useRoadmapCompletionError();
  const [focusedId, setFocusedId] = useState<string | null>(null);
  const [inspectionId, setInspectionId] = useState<string | null>(null);
  const [requirementId, setRequirementId] = useState<string | null>(null);
  const inspected = courses.find(course => course.id === inspectionId);
  const [dismissedQuery, setDismissedQuery] = useState<string | null>(null);
  const [nodes, setNodes, onNodesChange] = useNodesState<RoadmapNode>([]);
  const graphEdges = useMemo<GraphEdge[]>(() => {
    const byId = new Map(courses.map(course => [course.id, course]));
    return courses.flatMap(course => [
    ...course.prerequisites.map(from => ({ from, to: course.id, kind: "prerequisite" as const })),
    ...(course.prerequisiteOptions ?? []).map(from => ({ from, to: course.id, kind: "prerequisite" as const, conditional: true })),
    ...(course.corequisiteOptions ?? []).map(from => ({ from, to: course.id, kind: "corequisite" as const, conditional: true })),
    ...(course.corequisites ?? []).filter(from => !byId.get(from)?.corequisites?.includes(course.id) || from < course.id).map(from => ({ from, to: course.id, kind: "corequisite" as const })),
    ]).filter(edge => edge.from !== edge.to && byId.has(edge.from));
  }, [courses]);
  const focus = hoveredId ?? (query.trim() && query !== dismissedQuery ? selectedId : focusedId);
  const closeInspection = useCallback(() => {
    const node = shellRef.current?.querySelectorAll<HTMLElement>(".react-flow__node-course, .rf-mobile-course");
    Array.from(node ?? []).find(element => element.dataset.id === inspectionId)?.focus({ preventScroll: true });
    setInspectionId(null);
  }, [inspectionId]);
  const clearFocus = useCallback(() => { setHoveredId(null); setFocusedId(null); setInspectionId(null); setDismissedQuery(query); }, [query]);
  const path = useMemo(() => getHighlightedPath(focus, graphEdges), [focus, graphEdges]);

  useEffect(() => {
    setNodes(previous => {
      const byId = new Map(previous.map(node => [node.id, node]));
      const semesters = rows.map((row, index): SemesterNode => {
        const id = `semester-${index + 1}`;
        const old = byId.get(id);
        if (old?.type === "semester" && old.data.row === row) return old;
        return { id, type: "semester", position: old?.position ?? { x: 0, y: index * 186 + 32 }, data: { row }, selectable: false, draggable: true, deletable: false };
      });
      const cards = courses.map((course): CourseNode => {
        const old = byId.get(course.id);
        const data = { course, focused: false, related: false, shaded: false };
        if (old?.type === "course" && old.data.course === course && old.data.focused === data.focused && old.data.related === data.related && old.data.shaded === data.shaded && old.selected === data.focused) return old;
        return {
          ...old, id: course.id, type: "course", position: old?.position ?? { x: 156 + ((course.x - 140) / 165) * 192, y: ((course.y - 65) / 178) * 186 + 32 },
          data, selected: data.focused, zIndex: data.focused ? 30 : data.related ? 20 : 0,
          ariaLabel: `${course.code}, ${course.title}. ${course.status === "choice" ? "Choose a course for this requirement." : "Open course completion controls."}`, deletable: false,
        };
      });
      return [...semesters, ...cards];
    });
  }, [courses, rows, setNodes]);

  // Focus is presentation state: derive it in the same commit as the pointer event.
  const displayedNodes = useMemo(() => nodes.map((node): RoadmapNode => {
    if (node.type !== "course") return node;
    const focused = node.id === focus;
    const related = path.courseIds.has(node.id);
    const shaded = Boolean(focus) && !related;
    return { ...node, selected: focused, zIndex: focused ? 30 : related ? 20 : 0,
      data: { ...node.data, focused, related, shaded } };
  }), [nodes, focus, path]);

  const onNodeMouseEnter = useCallback((_: unknown, node: RoadmapNode) => { if (node.type === "course") setHoveredId(node.id); }, []);
  const onNodeMouseLeave = useCallback(() => setHoveredId(null), []);
  const openCourse = useCallback((course: FlowCourse) => {
    setFocusedId(course.id); onSelect(course.id);
    if (course.status === "choice") { setInspectionId(null); setRequirementId(course.requirementId ?? course.id); }
    else { setRequirementId(null); setInspectionId(course.id); }
  }, [onSelect]);
  const onNodeClick = useCallback((_: unknown, node: RoadmapNode) => { if (node.type === "course") openCourse(node.data.course); }, [openCourse]);
  const mobileGroups = useMemo(() => {
    const byTerm = new Map<string, FlowCourse[]>();
    [...courses].sort((a, b) => a.y - b.y || a.x - b.x).forEach(course => {
      const group = byTerm.get(course.term) ?? [];
      group.push(course);
      byTerm.set(course.term, group);
    });
    return [...byTerm.entries()];
  }, [courses]);
  const courseCodeById = useMemo(() => new Map(courses.map(course => [course.id, course.code])), [courses]);

  const positions = new Map(nodes.map(node => [node.id, node.position.x]));
  const corequisiteDirections = graphEdges.filter(edge => edge.kind === "corequisite")
    .map(edge => (positions.get(edge.from) ?? 0) <= (positions.get(edge.to) ?? 0) ? "1" : "0").join("");
  const edges = useMemo<Edge[]>(() => {
    let corequisiteIndex = 0;
    return graphEdges.map(edge => {
    const id = `${edge.kind}-${edge.from}-${edge.to}`;
    const active = path.connectionIds.has(id);
    const corequisite = edge.kind === "corequisite";
    const leftToRight = !corequisite || corequisiteDirections[corequisiteIndex++] === "1";
    return { sourceHandle: corequisite ? `corequisite-${leftToRight ? "right" : "left"}-source` : "prerequisite-source", targetHandle: corequisite ? `corequisite-${leftToRight ? "left" : "right"}-target` : "prerequisite-target", id, source: edge.from, target: edge.to, type: corequisite ? "smoothstep" : "default", markerEnd: { type: MarkerType.ArrowClosed, color: edge.kind === "corequisite" ? "#9a6f10" : "#0055a2", width: 14, height: 14 }, animated: false, selectable: false, zIndex: active ? 10 : 0, label: edge.conditional && active && (edge.to === focus || corequisite && edge.from === focus) ? "Conditional" : undefined, labelStyle: { fontSize: 10, fill: "#725710" }, labelBgStyle: { fill: "#fffaf0" }, ariaLabel: `${edge.conditional ? "Conditional course reference" : edge.kind} from ${edge.from} to ${edge.to}`, className: `${corequisite ? "rf-corequisite " : ""}${active ? "rf-path-active" : focus ? "rf-path-shaded" : ""}`, style: { stroke: edge.kind === "corequisite" ? "#b1841d" : "#5b87ad", strokeWidth: active ? 2.8 : 1.3 } };
    });
  }, [graphEdges, path, focus, corequisiteDirections]);

  if (compact) return <div ref={shellRef} className="rf-roadmap rf-mobile-roadmap">
    {completionError && <div className="rf-map-error" role="alert"><span>{completionError}</span><button type="button" aria-label="Dismiss error" onClick={clearRoadmapCompletionError}>×</button></div>}
    <div className="rf-mobile-intro"><strong>Course relationships</strong><span>Tap a course to update completion. Prerequisites and corequisites stay grouped by semester.</span></div>
    <div className="rf-mobile-groups">
      {mobileGroups.map(([term, termCourses], index) => <section className="rf-mobile-term" data-semester-index={index + 1} key={term}>
        <header><span>Semester {index + 1}</span><strong>{term}</strong><small>{termCourses.reduce((sum, course) => sum + course.credits, 0)} units</small></header>
        <div className="rf-mobile-courses">
          {termCourses.map(course => {
            const prereqCodes = [...course.prerequisites, ...(course.prerequisiteOptions ?? [])].map(id => courseCodeById.get(id)).filter(Boolean);
            const coreqCodes = [...(course.corequisites ?? []), ...(course.corequisiteOptions ?? [])].map(id => courseCodeById.get(id)).filter(Boolean);
            return <button type="button" className={`rf-mobile-course${course.status === "choice" ? " is-choice" : ""}${course.done ? " is-done" : ""}`} data-id={course.id} key={course.id} onClick={() => openCourse(course)} aria-label={`${course.code}, ${course.title}. Open course options.`}>
              <span className="rf-mobile-course-top"><strong>{course.code}</strong><small>{course.credits} u</small></span>
              <span className="rf-mobile-course-title">{course.title}</span>
              {(prereqCodes.length > 0 || coreqCodes.length > 0) && <span className="rf-mobile-relations">
                {prereqCodes.length > 0 && <span><b>Prereq</b> {prereqCodes.join(", ")}</span>}
                {coreqCodes.length > 0 && <span><b>Coreq</b> {coreqCodes.join(", ")}</span>}
              </span>}
              <span className="rf-mobile-status">{course.done ? "Completed" : roadmapStatusLabels[course.status as RoadmapStatus] ?? "Check requirements"}</span>
            </button>;
          })}
        </div>
      </section>)}
    </div>
    {inspected && <div className="rf-mobile-action-layer" role="presentation" onMouseDown={event => event.target === event.currentTarget && closeInspection()}>
      <RoadmapCourseActions key={inspected.id} courseId={inspected.id} requirementId={inspected.requirementId} modal onClose={closeInspection} onChoose={() => { setRequirementId(inspected.requirementId ?? null); setInspectionId(null); }}/>
    </div>}
    {requirementId && <RoadmapRequirementPicker key={requirementId} requirementId={requirementId}
      onClose={() => { setRequirementId(null); setInspectionId(null); setFocusedId(null); setHoveredId(null); }}
      onChosen={id => { setRequirementId(null); setInspectionId(id); setFocusedId(id); setHoveredId(null); onSelect(id); }}/>}
  </div>;

  return <div ref={shellRef} className="rf-roadmap" style={{ height: canvasHeight }} onKeyDownCapture={event => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const id = (event.target as HTMLElement).closest<HTMLElement>(".react-flow__node-course")?.dataset.id;
    const course = courses.find(course => course.id === id);
    if (course) { event.preventDefault(); event.stopPropagation(); openCourse(course); }
  }} onKeyDown={event => { if (event.key === "Escape") clearFocus(); }}>
    {completionError && <div className="rf-map-error" role="alert"><span>{completionError}</span><button type="button" aria-label="Dismiss error" onClick={clearRoadmapCompletionError}>×</button></div>}
    <div className="rf-map-help">{compact ? "Drag to move · Tap a course for options" : "Drag to rearrange · Click a course for options"}</div>
    <ReactFlow<RoadmapNode> nodes={displayedNodes} edges={edges} nodeTypes={nodeTypes} onNodesChange={onNodesChange}
      onNodeMouseEnter={onNodeMouseEnter}
      onNodeMouseLeave={onNodeMouseLeave}
      onNodeClick={onNodeClick}
      onInit={setFlow} onPaneClick={clearFocus} minZoom={compact ? .55 : .1} maxZoom={1.8} nodesDraggable nodesConnectable={false} edgesReconnectable={false} deleteKeyCode={null} selectionOnDrag={false} panOnDrag zoomOnPinch zoomOnScroll preventScrolling={false}>
      {courseGrid}
      {inspected && <NodeToolbar nodeId={inspected.id} isVisible position={inspected.y === Math.max(...courses.map(course => course.y)) ? Position.Top : Position.Bottom} align={inspected.x === Math.max(...courses.map(course => course.x)) ? "end" : "center"} offset={12}>
        <RoadmapCourseActions key={inspected.id} courseId={inspected.id} requirementId={inspected.requirementId} onClose={closeInspection} onChoose={() => { setRequirementId(inspected.requirementId ?? null); setInspectionId(null); }}/>
      </NodeToolbar>}
    </ReactFlow>
    {requirementId && <RoadmapRequirementPicker key={requirementId} requirementId={requirementId}
      onClose={() => {
        Array.from(shellRef.current?.querySelectorAll<HTMLElement>(".react-flow__node-course") ?? []).find(node => node.dataset.id === focusedId)?.focus({ preventScroll: true });
        setRequirementId(null); setInspectionId(null); setFocusedId(null); setHoveredId(null);
      }}
      onChosen={id => { setRequirementId(null); setInspectionId(id); setFocusedId(id); setHoveredId(null); onSelect(id); }}/>}
  </div>;
}
