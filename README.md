# Course Radar

Course Radar helps SJSU students explore catalog courses, track completed courses, plan semesters, and choose sections for a weekly schedule. Plans are personal planning aids; official SJSU requirements and enrollment information remain authoritative.

Live site: https://cmpe131.vercel.app

## Scope

| Page | URL | What it does |
| --- | --- | --- |
| Home | `/` | Product introduction with an animated preview |
| Overview | `/overview` | Program progress at a glance |
| Schedule | `/schedule` | Browse sections and build a weekly calendar |
| Planner | `/planner` | Place courses into semesters |
| Roadmap | `/roadmap` | Prerequisite map and requirement choices |
| Account | `/account` | Profile, program preferences, and sign-in |

- Covers SJSU catalog and program data, with dated section snapshots (not live seat availability).
- Guest mode works without an account; guest and account workspaces are kept separate.
- One in-app assistant (`ChatWidget`) can answer questions and make planner changes.

## Tech stack

| Layer | Technology |
| --- | --- |
| Frontend | React 19, TypeScript, Vite, plain CSS, React Flow |
| Backend API | NestJS, Prisma |
| Databases | PostgreSQL 17: one for catalog and guest data, one for accounts |
| Assistant | Python, FastAPI, LangGraph, Groq (model), Tavily (web search) |
| Local infrastructure | Docker Compose (databases) |
| Hosting | Vercel |

## Run it locally

### 1. Requirements

- Node.js 24+
- Docker Desktop (running)
- Python 3.11+ (only for the assistant)

### 2. Install

From the project root:

```sh
npm install
npm --prefix api install
python -m pip install -r agent_service/requirements.txt   # optional, assistant only
```

### 3. Environment files

```sh
cp .env.example .env               # Windows PowerShell: Copy-Item .env.example .env
cp api/.env.example api/.env       # Windows PowerShell: Copy-Item api/.env.example api/.env
```

The examples already match the local Docker databases and ports, so the only thing to add is your own keys:

| Where | Setting | Needed for |
| --- | --- | --- |
| `.env` | `OPENAI_API_KEY` | The assistant (advisor and answers) |
| `.env` | `GROQ_API_KEY` | The assistant (Course Action and Web Search agents) |
| `.env` | `TAVILY_API_KEY` | The assistant's web search |
| `api/.env` | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Optional: "Sign in with Google" (email accounts work without it) |

Without the assistant keys, the rest of the app still works. Never commit `.env` files or put secrets in `VITE_` variables.

### 4. Database (first time only)

```sh
docker compose up -d --wait postgres users-postgres
cd api
npm run clients:generate
npx prisma migrate deploy
npm run users:migrate
npm run prisma:seed
cd ..
```

This starts both databases, creates the tables, and loads the SJSU catalog data. You don't need to repeat it on later runs.

Optional, for the assistant's requirement answers (GE areas, US1–3 and similar): fill the requirement tables from the loaded schedule and catalog.

```sh
python -m pip install -r agent_service/requirements.txt
python -B -m scripts.import_requirements           # dry run: prints what would be imported
python -B -m scripts.import_requirements --write   # writes the rows
```

It reads `DATABASE_URL` from `api/.env`. Program-specific requirements also need the checked requirement records file (`--records path/to/checked.json`), which is not in the repository; without it, only campus requirements are imported.

### 5. Start the app

One command starts everything (databases, API, assistant, frontend):

```sh
npm run dev:all
```

Open **http://localhost:5175**. Press Ctrl+C to stop.

Or run each part in its own terminal:

| Part | Command | Port |
| --- | --- | --- |
| Databases | `docker compose up -d postgres users-postgres` | 5432, 5433 |
| Backend API | `npm --prefix api run dev` | 3004 |
| Assistant (optional) | `npm run agent:dev` | 8000 |
| Frontend | `npm run dev -- --port 5175 --strictPort` | 5175 |

The frontend needs the backend API running; the assistant is optional.

## Rebuild the 2026–2027 SJSU program dataset

Run these commands from the repository root. Each collector reads the public SJSU catalog.
Collect programs and roadmaps before courses so the course scan includes links from both.

```sh
npm ci
npx playwright install chromium --only-shell
python -m pip install -r scripts/requirements-import.txt
node scripts/collect_sjsu_programs.mjs
node scripts/collect_sjsu_roadmaps.mjs
node scripts/collect_sjsu_program_courses.mjs
python scripts/import_sjsu_programs.py
```

Check that each collector reports all pages saved before starting the next command.
If a collection fails, rerun it to resume. Outputs and fetch reports are under
`data/sjsu/2026-2027/programs/`. Use a fresh checkout for a fresh snapshot.
The final command writes `normalized.json` locally and prints the program,
missing-source, and official-roadmap counts. Check for a nonzero program count
and zero missing sources.

## Tests

```sh
npm test                  # frontend logic
npm run build             # type check and production build
npm --prefix api test     # backend
npm run agent:test        # assistant
```

## Troubleshooting

- **Port already in use:** another copy of the service is running. Stop it, or reuse it.
- **Database connection error:** make sure Docker Desktop is running and the URLs in `api/.env` match step 3.
- **Page shows HTML instead of data (`Unexpected token '<'`):** the API isn't reachable. Start it with `npm run dev:all`.

## More documentation

- [PRODUCT.md](PRODUCT.md): product behavior and constraints
- [DESIGN.md](DESIGN.md): visual design system
