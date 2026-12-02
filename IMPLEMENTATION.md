# Implementation notes

## 2026-11-29 · Planner assistant for multiple additions to past terms

The request `Add CMPE50 to Fall 2025, CMPE70 to Spring 2025` returned a generic `ValueError` in Vercel production. The deployment matched GitHub `main` at `9474d95`. OpenAI responses and both health checks succeeded. The production warning logged the exception class, so the exact failing branch is unconfirmed. A local replay showed how repeated intent rejections exhausted the shared 12-decision budget and produced the same error. The same deployment accepted the retry at 2:27 PM PST, and the retry screenshot identifies CMPE 50 as completed. The prior explicit-past-term behavior still resolves both terms using the saved starting term.

- Repeated rejected proposals now stop with a clarification. Budget exhaustion has a specific response and logs the request ID, phase, limit, and remaining decisions and tool calls. Expiry after a verified save reports the saved course and the course that was not attempted.
- The intent check compares the requested actions with the proposal. Course Action checks completion against the planner snapshot before dispatch. If CMPE 50 is marked completed, the agent asks whether to add only CMPE 70 to Spring 2025. Confirmation continues the existing action flow for CMPE 70. Both eligible courses still require individual workspace saves and acknowledgements.
- Five HTTP regressions use the exact prompt and scripted model responses. They cover both saves, the completed-course follow-up, repeated rejection, a decision limit before dispatch, and a time limit after the first save. The focused agent suite passed 129 tests. The full suite ran 419 tests with 44 failures, 1 error, and 6 skips. The same 45 failures and errors reproduced with the pre-fix agent code in their affected modules.
- Desktop Edge at 1440 × 1000 submitted the exact prompt through Planner with scripted model responses and the real local guest Workspace API. With both courses eligible, the Workspace API accepted two operations and the browser sent two successful receipts. With CMPE 50 already completed, the browser showed the clarification before any save and sent one successful receipt for CMPE 70 after `Yes`. Both cases matched the plan stored for the guest tab. The patched agent has been verified with scripted providers locally. Production remains on `9474d95`.

## 2026-11-27 · Retired assistant supervisor cleanup

The production assistant now has one required advisor path: `server.lifespan` → `graph.create_runtime_graph` → `assistant_graph.create_assistant_graph` → `AdvisorLoop`. Previously, `kimi_agent.py` contained both the current advisor hook and an optional older structured-decision supervisor with its own prompt, read/research loop, output repair, and clarification handling. Production already supplied the advisor; the optional supervisor remained in fixtures and decision-only evaluation tools.

- Removed `kimi_agent.py` and moved only the shared action routing, grouped/section preparation, interrupts, and acknowledgement verification into `assistant_graph.py`. Its constructor requires an advisor and an explicit action model, so there is no implicit old supervisor fallback.
- Removed the old supervisor's `read`/`research` result modes, `searches`, `research_sources`, `resume_pending`, observation state, and duplicate round counter. The current advisor retains its evidence ledger, tool calls, intent verification, conversation handling, and metrics. Course Action's separate interpretation/clarification contract is still used by the shared executor and retains its own `resume_pending` field.
- Removed the retired supervisor's four evaluation runners (`evaluate_kimi`, `evaluate_kimi_decisions`, `evaluate_kimi_acceptance`, `run_kimi_acceptance_to_completion`), their exclusive 60-case decision matrix, and their runner-specific tests. Current advisor, conversation, understanding, and action evaluation tools/data remain. Shared contract, memory, research, and action tests moved to `test_assistant_graph.py`; new regressions cover the current advisor's swap/replace, ordinary actions, section acknowledgements, rejected saves, and unrelated-state changes.
- Updated every graph caller, patch target, and browser backend fixture. Both fixture backends now emit current advisor tool calls. The action fixture also removed an obsolete `RequestManager(calendar_cache=...)` argument. README and `.env.example` describe the current OpenAI advisor and shared Groq services. Removed unused imports and duplicate dotenv loading.
- Retained Course Action, Web Search, research/ratings, action schemas, budgets, memory, the single `ChatWidget`, `PersistentPlanningStore`, and workspace API execution. Remaining `kimi_*` schema/config/memory identifiers belong to the current assistant and were not renamed. Existing unrelated working-tree changes were preserved.

Verification:

- Before cleanup: 434 agent tests discovered, 428 passed, 6 skipped. After retiring supervisor-only tests and adding/migrating current-path regressions: 413 discovered, 407 passed, 6 skipped. Skipped checks remain opt-in provider/PostgreSQL coverage. No paid-provider tests were enabled.
- `npm test`: 64 passed. `npm run build`: passed. Focused API action, schedule-sync, and chat-retention checks: 12 passed, 2 database checks skipped.
- `python -m agent_service.evaluate_advisor --output tmp/agent-cleanup-offline-eval.json`: 33/33 scripted full-graph harness cases passed. This checks controlled tools and wiring, not live model quality.
- Both migrated backend fixtures passed synthetic HTTP smoke checks for current-advisor requests, action dispatch, verified acknowledgement, and duplicate receipt handling. The browser fixture also checked greeting and preference learning; the action fixture checked starting-term clarification followed by action continuation.
- Reloaded only the local agent. Port 8000 and the canonical `5175/api/v1/agent/health` proxy identify PID 23112, started `2026-11-27T08:15:39.411Z`. The live graph contains the `advise` node and no retired supervisor decision/read loop. Evidence: `tmp/agent-cleanup-runtime/verification.json`. The first reload check rejected an old loaded commit; ancestry and the canonical proxy then established the intended service. A transient closing socket required the new process to be started after port 8000 cleared.
- Scoped `git diff --check` passed. No browser interaction, paid live-model request, deployment, commit, or push was performed for this cleanup. Live AI quality and browser end-to-end behavior were not re-evaluated.

## Schedule professor ratings · Handoff 02

Expanded sections request Rating, Difficulty and Would take again for each matched instructor using the shared profile ID and the agent's provider validation. The source link accompanies the values. The Schedule card omits the all-courses and retrieval-date line while the API still returns the timestamp. Section selection has its own request lifecycle.

Desktop Edge at 1440 × 1000 verified that CMPE 131 section 04 could be previewed, confirmed and added to a guest week while its ratings request was pending. Fixtures covered two instructor comparisons, multiple instructors, zero reviews, provider failure and unresolved identities. Six Node profile tests and fifteen Python ratings tests passed.

The initial live-provider check used a separate local port while the agent behind 5175 still returned 404. The project restart command reloaded the API and agent for the existing Vite process. Both CMPE 131 rating requests now return HTTP 200 through the default proxy. The live Edge check matched the rendered values to those responses and captured `tmp/professor-ratings-5175.png`.

Removed middle-dot separators from Schedule section cards, filters, weekly and agenda views, section picker and course details. The Schedule heading uses the same program separator as Planner. The shared detail drawer and section picker use the revised copy wherever they appear.

The Schedule API includes the provider's optional Would take again percentage for reviewed profiles. The card rounds it to a whole percent, including a real 0%, and omits it for missing or invalid values. Schedule uses the three aggregate metrics. The advisor retains its existing review lookup and evidence fields. After restarting the backend, live desktop verification on 5175 showed 50% for Ishie Eswar and 42% for Daphne Chen in `tmp/professor-would-take-again-5175.png`. The frontend build, 16 Python ratings tests and desktop fixture test passed.

## Professor identity matching

2026-11-26 · Handoff 01

- `scripts/sync-professor-profiles.mjs` generates `agent_service/data/professor-profiles.json` from official section instructor names and the cached SJSU Rate My Professors directory. The Schedule link imports it, and `ProfessorRatings` loads the same file from the agent container. Generating one decision per recorded instructor name avoids drift between the frontend build and the assistant. Course department is too weak to pick between profiles with the same name, so an ambiguous name remains unlinked. The generator still accepts exact names after normalizing accents and punctuation, and unique middle-name variations that preserve the first and last names.
- The previous snapshot had 2,463 names. Schedule matched 1,348, marked 58 ambiguous, and left 1,057 unmatched. The old advisor without a department hint matched 1,341, marked 60 ambiguous, and left 1,062 unmatched. The decisions differed for 21 names. Ishie Eswar was linked to profile `1846569` only in Schedule. Mark Ammar Rayes was linked to `1215145` only in the advisor. A department hint could select two different Juan Gomez profiles for CMPE and CS.
- The refreshed section roster has 2,478 names across 14,045 sections in Fall 2026, Winter 2027, and Spring 2027. The shared table has 1,303 exact matches, 50 similar matches, 58 ambiguous names, and 1,067 unmatched names. There were zero differences between the table and the advisor lookup for those names. Schedule decisions for the earlier 2,463 names were preserved. The RMP directory snapshot is dated November 9, 2026.
- Handoff 02 should use the original `offering.instructors` string as the key. `profiles[name]` supplies `{ id, name, match }` and `unresolved[name]` supplies `ambiguous` or `unmatched`. A name absent from both maps is `unmatched` pending the next sync. The agent's `ProfessorRatings.resolve_profile(name)` returns the same profile or `{ reason }`. Ratings lookup exposes `profile_id` for a match and still validates the provider response against that ID, the profile name, and the school. A missing identity snapshot disables ratings while the advisor continues to answer.
- Regenerated with `npm run data:professors -- --cached` using the local API. The frontend build, 64 Node tests, 12 Python professor tests, and 28 Python advisor tests passed. Desktop Chrome on port 5175 showed the Ishie Eswar link to `1846569`, the ambiguous label for Juan Gomez, and the unmatched label for Mark Ammar Rayes. The dev and preview proxy limit `/agent` to its route boundary so Vite can serve the shared JSON module. The JSON module and both agent health paths returned 200 locally. Provider ratings were tested with fixtures. Live RMP responses and production deployment were outside this check.

## 2026-11-25 · Workspace navigation and assistant alignment

- The shared product header places the current-page mark directly on its divider. Account uses the same mark on desktop.
- Overview, Schedule, Planner, and Roadmap share the assistant bar’s outer dimensions, position, and submit control styling. Planner uses the same bar for Courses and Ask. Bottom clearance lets users scroll past the fixed bar to reach the last page content.
- Removed the Overview and Planner page footers and the unused workspace footer. Overview puts catalog recovery near the page heading and lists official sources in its requirements disclosure. Planner shows its official program link beside its heading when a source is available. Schedule retains its section-data source note.
- Verified on the running desktop app at port 5175. The five product headers aligned their marks with the divider. On four assistant pages the compact bar measured 320 × 48 CSS pixels and sat 24 pixels above the viewport edge. On Planner, slash opened Courses, Tab switched to Ask, and Escape returned to the compact bar.
- The read-only Computer Engineering preview exposed the official SJSU catalog link on Overview and rendered 48 nodes on Roadmap. Both pages kept roughly 24 CSS pixels between the final panel and the compact bar at maximum scroll. Home rendered its landing preview and footer.
- The production build and all 62 frontend tests passed. The Impeccable scan reported existing style advisories and warnings in the scanned files. Browser verification exercised guest navigation and assistant controls without sending a new assistant request.

### Account label alignment

- Account inherits the same type and current-page colors as the adjacent navigation links. The shorter outline balances its visual weight and keeps the label on the same baseline without a position offset.
- Compared the before and after desktop renders on Overview and inspected the active Account state. Checked the shared typography and indicator across all five product routes. The focused Impeccable scan returned no findings.

### What-if major dropdown

- Overview and Roadmap reuse the searchable `SelectionMenu` from Account for the What-if major picker. The list scrolls within its own panel. The existing preview action, eligible program list, and loading and error states drive the new control.
- On the live desktop app at port 5175, tested wheel scrolling, search, Enter selection, the Computer Engineering preview on Roadmap and Overview, and Escape with focus restored to the trigger. The build and 62 frontend tests passed. The focused Impeccable scan returned no findings.
- Restored the original trigger height of 38 px, 12 px medium label, and 5 px corners. Its width is capped at 755 px, based on the old control measured with the current catalog. The shared menu still controls search, scrolling, and selection.

### Overview semester chart alignment

- The Subject/Status selection background follows the active button’s inset inside the frame. The control uses its existing dimensions and typography.
- The chart’s short Summer axis label uses `SU` and the two-digit year. Its full term caption and accessible chart description still show the term name.
- Verified both toggle states and the aligned semester captions using an isolated desktop guest tab with eight numbered terms and Summer 2026. The build and all 62 frontend tests passed.

### Roadmap semester progress

- The selected semester shows the same completion meter as the other semesters. The sliding background marks selection and the green fill reflects the existing completed-requirement count. The accessible button label announces that count.
- Checked selected semesters at 0%, 40%, and 100% in an isolated desktop guest tab. The build, all 62 tests, and the focused Impeccable scan passed.


## 2026-11-27: deployed UI parity PR

- PR #14: https://github.com/mthinhngn/cmpe131/pull/14 (commit `2b138d6`, base `31165b5`).
- Compared the canonical root checkout on port 5175 against current origin/main and transferred 29 genuinely different UI files. Retained the merged Account transcript loading/error/Retry behavior from `33b68db`.
- Included the companion ratings CSS, calendar typography, radar branding/favicon, shared header, Account copy, Overview refinements, searchable What-if control, Planner subject-chip scrolling, and Roadmap completion meter.
- The PR contains those UI files and a task-specific `IMPLEMENTATION.md`. No temporary validation helpers, simulated data, screenshots, build output, dependency junctions, or unrelated backend/eval changes were committed.
- Production build passed. Frontend tests: 55/56; the technical-elective classification failure was reproduced from source exported directly from origin/main. The route-check script could not start because Playwright is absent; no dependency was installed.
- Desktop production-build verification used Orca with real local API/agent data: Schedule ratings and section preview; Account guest picker; Overview/Roadmap What-if preview with 48 nodes; Planner slash/Tab/Escape and a rendered subject-strip wheel event (scrollLeft 0 to 86). Source detector reported 31 style warnings/advisories and no error-severity findings.
- Temporary port 5186 was only a build verification server. Port 5175 and C:/Users/thinh/CMPE131 remain the sole main local instance. No production deployment or authenticated transcript-flow verification is claimed; PR is open and unmerged.


### PR #14 production verification

- Merged PR #14 by squash at `8339fb1b2eb82a6f086deb9db7372fc59fc70c54` after verifying the exact reviewed head `2b138d6`, clean mergeability, and successful Vercel checks. No follow-up source changes were made.
- Vercel deployment `dpl_74oouJ7Ac81JsNirbJAdQe3MTRhS` reports READY / production, commit `8339fb1`, and alias `cmpe131.vercel.app`.
- Live assets include the ratings flex/gap rules, Radar Mono, radar brand beam and favicon. Agent health and professor 1218803 ratings both return HTTP 200.
- In an isolated production guest tab, selected Computer Engineering, searched MATH 33LA, expanded Section 01 and verified actual Plamen Koev metrics (3.3 / 3.1 / 60%). Computed ratings layout is flex with gap 2px 12px; live hour labels use Radar Mono and the compact accessible week heading is present. Inspected the rendered desktop screenshot.
- Canonical local port 5175 remains running. No root pull, reset, source overwrite, or local service restart was performed.


## 2026-11-27: public asset cleanup audit

- User requested deletion of unused public files while retaining everything the app needs. Inspected the canonical root checkout (main local instance on port 5175), active document entries and their imported CSS, nested showcase dependencies, and the freshly built CSS output.
- Inventory: 19 files / 1,047,448 bytes. Seven font binaries are referenced by CSS emitted in the production build: DM Sans, Hanken Grotesk, Inter Tight, Inter, JetBrains Mono, Manrope and Newsreader. Retained their seven accompanying license files.
- Home loads LandingMapEmbed, which loads /showcase/index.html; that document loads base.css and base.js. Retained all three. The HTML entries reference favicon.svg.
- privacy.html is a standalone public policy page. No internal app link was found in the inspected source, but absence of an import is not evidence that a directly accessible public page is unused; external links/configuration were not audited. Retained conservatively.
- No files were proven unused, so no public file was deleted or rewritten. No commit or push was performed for this audit.
- Verification: npm run build passed. Checked all seven font URLs against emitted CSS, all font/license pairs, the Home iframe and nested CSS/script references, favicon reference, privacy page content, and the presence of all 19 assets in dist. No new browser run or external OAuth-console inspection was needed/performed; no visual or runtime app change was made.


## 2026-11-28: PR #15 independent review

- Reviewed exact head `2521f5a76ce5c571b72204c5b60d713b73aed39f` (Student Feedback). PR remained open and unchanged after verification. No source edits, review comments, commits, pushes or merges were made.
- Preview GET /api/v1/feedback/CMPE%20131 returns HTTP 500. Retrieved the correlated request/runtime logs: PrismaClientInitializationError says `Environment variable not found: DATABASE_URL`. `vercel env ls preview` reports no variables. This is a Preview configuration problem; a missing table was not established as the cause of this 500.
- Built the exact PR frontend from an ignored archive with the unchanged dependency manifest/lockfile: TypeScript and Vite build passed. Prisma schema validation passed.
- Executed the actual SQL migration inside a unique schema in a transaction on the local PostgreSQL container. Table, index, insert, default Student author and timestamp worked. Rolled back the transaction and confirmed zero leftover review schemas. No production database, migration history or existing local table was changed.
- Reproduced controller logic directly and through real local Nest HTTP routes using an isolated in-memory Prisma substitute. Ratings 0, 6 and 2.5 return 400; `true` returns 201/stored 1 and `[5]` returns 201/stored 5. With 60 reviews (latest 50 rated 1, older 10 rated 5), the controller reports count 50 and average 1 instead of count 60 and average 1.6667.
- Browser verification used the exact built UI and actual PR FeedbackController on temporary loopback ports 5192/5191; feedback persistence was memory-only. Other catalog requests used the real local API. Opened Schedule -> CMPE 131 -> Requirements & details. Empty feedback, minimum-length warning, a 4-star submit, cleared comment field, updated average/count/comment, read failure and Retry recovery all worked. No public or production review was submitted.
- Rendered UI still uses an unstyled browser-native textarea and submit button; computed textarea font is monospace. Screenshot inspected: C:/Users/thinh/AppData/Local/Temp/orca-browser-screenshots/3c1193e6-7c9c-4c31-89df-86f5029b8a1e-screenshot.png.
- Remaining concerns: count/average truncate at 50; rating type coercion accepts booleans/arrays; public anonymous writes have no rate limiting/moderation; production still requires the migration. Did not execute a production migration, provide Preview credentials or verify a real-database browser submission.
- Closed the review tab and stopped only the two verification servers. The canonical root local app on port 5175 and the pre-existing process on 5190 were left intact.

## 2026-11-28: PR #16 integration and donut caption fix

- User authorized checking conflicts, merging PR #16, and fixing the observed error. GitHub reported MERGEABLE. Root main had a local cleanup commit absent from origin and many unstaged changes.
- Retained the complete pre-integration work in refs/backups/pr16-user-work (stash 84f7b6ee7f3985ff3b04e1d2f6dbdf3134a67129) and a tracked snapshot in refs/backups/pr16-before-merge. Neither backup was pushed.
- Merged PR head into local main. Resolved eight stash-application paths: retained new PR behavior in ProgramFields, ProgramRequirements, ReferenceOverview and SemesterPlanner; retained equivalent fallback assertions with stronger PR coverage in course-subject; preserved local Account transcript overrides plus the new semester selector; preserved local professor mapping and tests. Restored colliding untracked assets and this implementation report. The index was returned to an unstaged state.
- Caption root cause: required-major-unit wording exceeded the width of the donut hole. Added a maximum width proportional to the existing ring-size token, centered the caption, and enabled balanced wrapping with readable line height. No new primitive or dependency.
- Isolated remote fix commit 20968acce22defdf30d0daeb8ceb3dea3d04f040 changes only src/overview-bento.css on top of the PR head; no unrelated local edits or local documentation are included.
- Verification: production build passed for both the PR snapshot and integrated root checkout; 17 targeted PR frontend tests passed; 23 integrated-root frontend/store tests passed; 5 PR API bootstrap tests passed. Inspected desktop screenshot with the caption contained inside the donut.
- Replaced the temporary PR frontend/API processes with the canonical root dev:all launcher.
- PR #16 merged on GitHub at 2026-11-29T07:35:42Z, merge commit a95a97a9e66ed96736af415ba4fab41a411b01f6. Vercel Preview and Preview Comments checks passed before merge. Root main incorporates the remote merge; no unresolved index entries remain.
- Final desktop browser verification on canonical root: selected CMPE 30 lecture 01 plus hybrid lab 15, confirmed sections, and navigated back to Overview. The saved guest selection reloaded with two sections, Ben Reed / Khalil Estell and correct meeting labels. The previous apparent hang was the section-confirmation workflow awaiting input; no save-code change was needed.
- At desktop 1440x1000, DOM geometry confirms all four caption corners fit inside the donut hole; caption width 104.4px inside the 180px ring. Screenshot inspected: tmp/pr16-review/overview-fixed.png.
- Root API, agent and frontend are running from the canonical checkout via npm run dev:all -- --no-open. Guest changes remain temporary to this tab. No signed-in account write, live AI answer, production database migration or mobile verification was performed.

## 2026-11-28: Catalog test failures after PR #15

- Inspected git state first. Local main (d58db93) and origin/main (fcb8174, PR #15 merge) have diverged; the only tracked difference is the PR #15 feedback files. Local uncommitted work was preserved. Nothing was reset, pulled, committed or pushed.
- Failure 1 (frontend, tests/course-subject.test.mjs): the failing "department list for the active major" test exists only on the PR #15 head b0cd41a and in stale ignored copies under tmp/. Local HEAD and the merged origin/main already carry the updated test ("technical-elective-looking courses use the outside-roadmap fallback until catalog metadata classifies them"). It keeps the plain outside-roadmap fallback as `university` and core membership as `major`, and leaves technical classification to catalog `plannerCategory`. No source change was needed and no hardcoded list was reintroduced.
- Failure 2 (GitHub API, four bootstrap tests reading `courseEligibility.map`): these were run against the PR #15 head, whose fixture predates `courseEligibility`. The merged origin/main fixture already provides the collection. The local fixture now provides it with the real query shape: `id`, `catalogVersionId`, `requirementKey: "technical-electives"`, the eligibility fields and `course.code`. The controller was not changed and no fallback was added.
- Failure 3 (local API, two bootstrap tests): api/test/bootstrap.test.ts declared `courseEligibility` twice, and the older catalog.sjsu.edu/2026-09-09 entry overwrote the newer fixture. Removed the duplicate. `withEligibility=false` now yields an empty collection, so the requirement lookup returns `no_source` with no courses, while legacy `programMetadata.technicalCodes` still classifies CMPE 132 for Planner. Department-only, section-restricted (CMPE 180 sections 01/02) and source-provenance assertions are unchanged.
- Verification on the local checkout: `npm test` 74/74 passed, 0 skipped. `npm --prefix api test` 87 tests, 82 passed, 0 failed, 5 skipped (all real-PostgreSQL integration tests; no DATABASE_URL, so they were not exercised). `npm run build` and `npm --prefix api run build` passed.
- Merged-state check: a temporary worktree at fcb8174 with local uncommitted changes and untracked test files overlaid. API: 93 tests, 88 passed, 0 failed, 5 skipped (same PostgreSQL tests). All 6 feedback controller tests passed. Frontend: 73 passed, 1 skipped (the professor match report is gitignored and absent in a fresh tree). Builds were not rerun there because the shared Prisma client was not regenerated for the feedback model. The worktree was removed afterward.
- No browser or real-database checks were run for this change.
- Follow-up: merged origin/main into local main as bc3b905 ("Merge origin/main: fixing API endpoints"). The merge contains only the 8 PR #15 files; local uncommitted work stays uncommitted. Regenerating the Prisma client needed the running dev:all API stopped (it held the query-engine DLL), so dev:all was stopped. The first restart exited when the services it reused went away. In the meantime an API had been started separately from an Orca terminal (`npm --prefix api run start`, port 3004, merged build); it was left running. The second dev:all reuses that API, starts the agent and frontend, and stayed healthy for 90s (5175, 3004 and 8000 all returned 200). After the merge: `npm test` 74/74; `npm --prefix api test` 93 tests, 88 passed, 0 failed, 5 skipped (real-PostgreSQL tests, not exercised); feedback 6/6; both builds passed. Not pushed.

## 2026-11-28: Restore local service availability after repeated auth failures

- Correlated user screenshots with Vite ECONNREFUSED errors on /api/v1/auth/me during repeated Nest watch recompiles. The launcher subsequently reported api exited (1) and deliberately stopped all children. Verified no listeners remained on 5175, 3004 or 8000; this explains the later Failed to fetch state. The captured API log does not establish why the watch parent exited with code 1.
- Restored the canonical root API using npm --prefix api run start (compiled API, no source watcher), frontend using npm run dev -- --host 127.0.0.1 --port 5175 --strictPort, and agent separately using npm run agent:dev. Separate Orca terminals remove the launcher shutdown coupling for this running session. Existing database volumes, login sessions and source edits were preserved.
- Reopened Roadmap in the Orca browser and fetched auth/me from the page with credentials included: HTTP 200, application/json, user field present. Actual Chrome window could not be automated; its stale error still requires a reload after recovery.
- Operational change only: dev:all default watch behavior was not changed. A later API source change requires an intentional rebuild/restart to reach the compiled API running now.
- Stability check completed: 9 sampling rounds, 27 successful requests across proxied auth/me, proxied health and Roadmap HTML, no failures, API pid remained 21700. Final in-browser credentialed auth/me, API health and agent health all returned HTTP 200 with valid JSON; Roadmap rendered its normal guest no-program state.
- Agent startup attempt found port 8000 already occupied by a newly healthy canonical-root agent (pid 17544); reused that process. The redundant attempted agent exited without stopping the existing service.


## 2026-11-29: Prefer PR #19 Student Feedback styling across course drawers

- Source: PR #19 head `ad368a309c0da2484c577683059599d346cad898`. Reused all its CSS declaration values in `src/course-feedback.css`; `CourseFeedback.tsx` imports this stylesheet so the existing shared component owns its styles. No new primitive, dependency, or assistant surface was added.
- Replaced the PR's `.workspace` prefix with `:is(.workspace, .pb-page) .detail-drawer`. Schedule uses Workspace, while Planner renders its full-details drawer inside `.pb-page`. This selector applies the same feedback design to both without changing page wrappers. It is also specific enough to beat the inspector's generic heading style; an explicit Inter heading font preserves the PR typography.
- Kept the PR's spacing, gold stars, form layout, textarea, button, disabled state, links, and small-screen declarations. Required verification remains desktop only. Existing theme tokens remain inherited, so accent colors follow the host page as they did in the PR.
- Browser checks exposed a separate blanket rule in `field-focus.css` suppressing the PR textarea focus outline with `!important`. Excluded feedback textareas from that rule using a zero-specificity `:where()` exception; other fields retain their existing focus treatment.
- Alternative: appending the original CSS to workspace.css would retain the Planner scope defect; adding `.workspace` to Planner would apply unrelated workspace layout rules. Component-owned CSS and narrow selectors keep the integration local.
- Verification: TypeScript/Vite production build passed before the focus exception; the final build result is recorded below. A source comparison confirms every PR declaration value was retained, with only the shared selector and explicit heading font adapted. Scoped diff whitespace checks passed.
- Desktop browser verification used the real Schedule and Planner routes at localhost:5175. The normal guest catalog was empty, so the real CourseFeedback and AuthProvider components were mounted in temporary drawer fixtures beneath each route's actual wrapper. Only those fixture auth/feedback responses were mocked; the fixture rejected feedback writes. Both routes showed Inter, a 20px heading, 24px top padding, a 13px form gap, 105px textarea minimum height, 42px button minimum height, gold stars, disabled opacity 0.55, and a solid 2px textarea focus outline. Screenshots of both routes were inspected. This establishes CSS coverage and rendering, not authenticated API/database behavior or the complete course-opening flow.
- The temporary browser tab was closed, removing fixture data and fetch overrides. Local Vite (5175) and compiled API (3004) were started from the canonical root after confirming both ports were free; the proxied health endpoint returned 200. Agent service was not started. No database migration, real feedback submission, environment edit, remote merge, commit, push, or deployment was performed. Vercel Preview origin/database configuration remains a separate issue.
- Final verification: `npm run build` passed after the textarea focus exception (TypeScript and Vite, 2,135 modules).


## 2026-11-29: Restore local feedback database for manual testing

- User reported Feedback could not be loaded while testing the PR #19 styling. Reproduced GET /api/v1/feedback/CMPE%20131 returning HTTP 500. The current local API log reported Prisma P2021: public.CourseFeedback did not exist.
- Read both pending SQL migrations and confirmed the active CLI database target was localhost:5432/course_radar. Migration status showed only 20261127022458_add_course_feedback and 20261129061801_feedback_require_user pending. The database also records an older 20261125090000_graduation_requirements migration absent from this checkout; that pre-existing history difference was left intact.
- Ran npx prisma migrate deploy from api/. It successfully applied exactly those two additive feedback migrations (table/index creation, then nullable userId and unique course/user index). No reset, seed, source change, or production operation was performed.
- Verification: the same feedback GET through the local Vite proxy returned HTTP 200 with count 0, average null, and an empty items array. This verifies the real read path and database schema; authenticated submission remains for the user's manual test. The existing UI Retry button can load the newly available data without discarding the comment draft.

## 2026-11-30 — Repair assistant regressions reproduced before PR #18

- The advisor eval and availability tests share the pinned requirement schedule fixture. The eval includes catalog-only courses for planner actions and conversation coverage. This keeps offline scoring repeatable when local schedule exports are refreshed or absent.
- The answer verifier checks direct English assertions about exact seat counts and clear timetable fit against cited evidence before calling the judge. Exact seat counts require a matching section. Fit checks carry the class numbers evaluated by the availability service, so a clear result for one section cannot verify another section. Conditional advice and broader comparisons continue through the semantic judge.
- The dated-seat eval now checks the recorded count for AMS 10 class #23706. The runtime wiring test expects the structured `AnswerForm` used by the current graph.
- Verification in an isolated copy without local schedule exports passed 151 focused assistant tests, including all 33 scripted advisor scenarios, and 32 data import tests. The 419-case assistant suite went from 45 failures and 51 errors to 43 failures and 1 error. All 44 remaining cases were present in the baseline, primarily in the ongoing requirement-record tests.
- Verification used scripted providers with six optional PostgreSQL and live-provider tests skipped. The pinned schedule fixture was already present as an untracked workspace file at the start of the repair.

## 2026-11-30 — Restore the requirement lookup fallback

- The typed requirement templates added in `a20c39f` bypassed the `direct_requirements` constructor flag and removed the corresponding lookup branch. When a template was unavailable, read-only questions fell through to general model calls. Restoring the scoped lookup resolved 39 of the remaining 44 failures on its own.
- Keep `AnswerForm` as the first response path. If it declines or is unavailable, an enabled read-only fallback uses the existing scope, term and filter validation. The lookup retains its evidence and tool budget. Planner requests continue through the action path.
- Keep course summaries for term-based lists and show section-specific eligibility conditions under the relevant course. The regression scorer checks the full section set in the evidence and validates any displayed class numbers against the corresponding course. Membership fixtures carry code-checked record metadata and the scorer supplies the cited evidence ID.
- Verification in the isolated checkout ran 419 assistant tests with six opt-in skips, 100 focused requirement tests with 16 passing subtests, and 32 data import tests. The checks exercised scripted providers and captured fixtures.

## 2026-12-01 — Integrate the recovered assistant on port 5175

- Port 5175 serves the canonical `C:/Users/thinh/CMPE131` checkout. Its Vite proxy reaches the Python agent on 8000, started from the same checkout, and the existing API on 3004. The agent health response identifies canonical `HEAD` `ca096ec` with local changes.
- Merged the recovered advisor and action fixes into the canonical assistant graph, preserving its evidence-backed requirement lookup and planner receipt handling. The live flow covers open requirement recommendations, direct course opening, catalog fallback for unpublished terms, and graduation or next-term plans. The three wording fixes cover singular completion, distinct Best bets, and section-only confirmation for an already-planned course.
- The desktop replay exposed an ambiguous action schema for replacement and plural copy for a one-course plan. The tool schema now defines each action and the order of the course pair. A plan containing one addition asks “Add this course to your plan?”
- All 32 desktop checks passed their final assertions using the live model and catalog with isolated guest Planner state. The section-only save left the course in its original term. An unplanned course was added before section selection. The graduation proposal saved five courses in the expected two terms. A valid swap and replacement saved, and a swap that broke prerequisites was rejected. The browser runs did not exercise an uploaded transcript or authenticated persistence. The guest transcript lookup returned an unavailable message.
- The canonical Python suite passed 413 tests with six skips. The root Node suite passed 77 tests. The targeted API suite passed two tests and skipped its PostgreSQL receipt test. TypeScript and the scoped diff whitespace check passed.
- The recovery backup matched the requested line counts before the wording fixes. Its replay applied 55 patch entries, skipped one recorded failure, and reproduced 21 shell edits. The external regression suite passed 140 tests at recovery and 143 after the wording fixes. The recovery checkout's legacy suite retained the baseline of 14 failures, 46 errors and six skips. The recovery checkout also passed 71 Node tests, four targeted API tests with one skip, and TypeScript after the wording fixes.
- Browser evidence is in `tmp/5175-main-dry-*.log`. The original recovery replay summary is under `assistant-actions-recovered-2/tmp/recovery2/replay-final-summary.log`.
