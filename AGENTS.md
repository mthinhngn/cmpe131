# Course Radar project guidance

## Changes, pushes, and pull requests

- When reporting changes, list each file you changed with its line counts in `+N / -N` format. Include added and deleted files. Before requesting push or PR approval, show the same breakdown for the full set of changes that would go out.
- Ask for and wait for my explicit approval before pushing to any remote branch or creating any pull request, including a draft. In the approval request, name the target branch and show what would be sent.
- I write my own PR titles, descriptions, templates, GitHub comments, and comment headings. Ask before drafting or editing any of that on my behalf. Use the wording I provide and ask before changing it.
- When I ask for wording help, write comments and headings in plain, natural language. Be specific about the change or concern and avoid boilerplate. Keep code comments short and explain why the code does something when that would help the reader.

## UI component source

For UI component work, follow the project ui-flow skill. The official shadcn/ui source is available in `.references/shadcn-ui/`; run `npm run ui:sync` if it is missing.

Search that source for useful component behavior, examples, and required dependencies before writing a new primitive. Adopt only the components needed by the task into `src/components/ui/`, and adapt their styling to the project's `DESIGN.md`. Preserve the current catalog, planner, schedule, and assistant data flows.

The reference checkout is upstream source material, not part of the app or its dependency graph. Do not run its monorepo installation or replace the app's theme with its defaults. The active landing and workspace use plain CSS. Inspect existing files before adding or replacing primitives. Preserve upstream license notices when copying source.

## UI orchestration

For frontend/UI, component, chart, layout, styling, animation, responsive, or redesign work, use the project `ui-flow` skill. For substantial UI work, read `PRODUCT.md` and `DESIGN.md` first: `PRODUCT.md` defines product intent and `DESIGN.md` defines visual direction. Preserve both unless the current request explicitly asks to change them. Let `ui-flow` decide when a specialist skill is relevant instead of invoking every design skill automatically.

## Canonical project and UI

This repository is the single active project; in development the frontend runs on port 5175. Preserve the approved desktop Home (`landing-entry.ts` + `main-landing.html`), Overview (`ReferenceOverview`), Schedule (`CourseExplorer` + `ExplorerWeek`), Planner (`SemesterPlanner`), and Roadmap (`PrerequisiteMap`). Keep the active Home animation under `public/showcase/`. Keep `Workspace` as shared navigation only. Do not introduce alternate screen implementations or another assistant surface.

All new backend, AI, and browser tests must integrate with these screens. The sole assistant is `ChatWidget` using the Course Action + Web Search service through `/agent`. Planner actions must save through `PersistentPlanningStore` and the authenticated workspace API before acknowledgement. Accounts, saved plans, completion records, and schedules must continue to share that store. Desktop is the required verification target.
