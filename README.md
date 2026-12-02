<p align="center">
  <img src="public/favicon.svg" width="120" alt="Course Radar">
</p>

# Course Radar

### Plan your SJSU degree in one place

![SJSU schedule refresh](https://github.com/mthinhngn/cmpe131/actions/workflows/sjsu-schedule-refresh.yml/badge.svg)
![Node.js](https://img.shields.io/badge/Node.js-24+-339933.svg)
![Python](https://img.shields.io/badge/Python-3.11+-3776AB.svg)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-17-4169E1.svg)

> **Live site:** [cmpe131.vercel.app](https://cmpe131.vercel.app)

Course Radar helps SJSU students **browse courses**, **track what they've completed**, **plan semesters**, and **build a weekly schedule**. A built-in **AI assistant** answers course and requirement questions and can edit the plan for you.

## How it fits together

```mermaid
flowchart TB
  subgraph Browser["Browser · React app :5175"]
    direction LR
    Overview["Overview<br/>degree progress"]
    Schedule["Schedule<br/>weekly calendar"]
    Planner["Planner<br/>semester plan"]
    Roadmap["Roadmap<br/>prerequisite map"]
    Chat["Chat panel<br/>AI assistant"]
  end

  API["NestJS API :3004<br/>catalog · plans · schedules · accounts"]
  Advisor(("AI assistant<br/>FastAPI :8000<br/>LangGraph + OpenAI"))

  subgraph Helpers["Assistant helpers"]
    direction TB
    Action["Course Action<br/>Groq or OpenAI fallback"]
    Web["Web Search<br/>OpenAI/Groq + optional Tavily"]
    RAG["Catalog search<br/>LlamaIndex"]
  end

  subgraph Data["PostgreSQL 17 · Docker"]
    direction TB
    CatalogDB[("Catalog DB<br/>courses · sections · pgvector")]
    UsersDB[("Accounts DB<br/>users · saved plans")]
  end

  Browser <-->|"/api"| API
  Chat <-->|"/agent"| Advisor
  Advisor --> Helpers
  API --> Data
  Helpers -.->|"reads catalog"| Data
```

## Which part handles what?

```mermaid
flowchart TD
  Q{"What did the student ask?"}
  Q -->|"course info /<br/>prerequisites"| Course["Catalog lookup<br/>course details from the database"]
  Q -->|"requirement /<br/>GE area"| Req["Requirement tables<br/>lists the courses that count"]
  Q -->|"sections /<br/>seats / times"| Sec["Section snapshot<br/>table of every section"]
  Q -->|"can I take it?"| Fit["Fit check<br/>prerequisites + timetable"]
  Q -->|"reviews /<br/>professors"| Web["Web Search agent<br/>Tavily · Reddit · RateMyProfessors"]
  Q -->|"policy /<br/>general questions"| RAG["LlamaIndex<br/>catalog search"]
  Q -->|"change my plan"| Past{"Past term?"}
  Past -->|"yes"| Done["Mark course completed"]
  Past -->|"no"| Move["Add · move · remove<br/>in Planner"]
  Done & Move --> Save["Browser saves through<br/>the workspace API, then<br/>the assistant confirms"]
```

## What's inside

| Feature | Description |
|---|---|
| **Overview** | Degree progress at a glance. |
| **Schedule** | Browse sections and build a weekly calendar. |
| **Planner** | Place courses into semesters. |
| **Roadmap** | Prerequisite map and requirement choices. |
| **Assistant** | Answers course questions and adds, moves, removes, or completes courses in your plan. |

## Agent flow

What happens to one chat message:

```mermaid
flowchart TD
  Msg["Student message<br/>+ current plan"] --> Advisor["Advisor<br/>LangGraph + OpenAI"]
  Advisor <-->|"looks up facts"| Tools["Read tools<br/>catalog · sections · requirements<br/>LlamaIndex · web search · reviews"]
  Advisor --> Decide{"What does the<br/>student need?"}

  Decide -->|"missing info"| Ask["Ask the student"]

  Decide -->|"an answer"| Verify{"Verifier<br/>matches sources?"}
  Verify -->|"yes"| Answer["Answer with sources"]
  Verify -->|"no"| Unsure["Say what could<br/>not be verified"]

  Decide -->|"a plan change"| Intent{"Intent check<br/>matches request?"}
  Intent -->|"no"| NoChange["No change made,<br/>ask to restate"]
  Intent -->|"yes"| Action["Course Action<br/>checks course, term,<br/>prerequisites"]
  Action -->|"past term"| Done["Mark completed"]
  Action -->|"future term"| Move["Add · move · remove"]
  Done & Move --> Save["Browser saves through<br/>the workspace API"]
  Save --> Ack{"Save<br/>confirmed?"}
  Ack -->|"yes"| Confirm["Tell the student<br/>it's done"]
  Ack -->|"no"| Failed["Report what<br/>was not saved"]
```

## Tech Stack

- **Frontend:** React 19, TypeScript, Vite, React Router, React Flow, React Markdown
- **Backend:** NestJS, Prisma, Express, Google Sign-In
- **Database:** PostgreSQL 17 (two databases: catalog and accounts), pgvector
- **AI assistant:** Python, FastAPI, Uvicorn, LangGraph, LangChain, LlamaIndex
- **AI services:** OpenAI, Groq, Tavily, Langfuse

## Project layout

```
cmpe131/
├── src/              # React frontend (pages, planner, schedule, chat panel)
├── api/              # NestJS API + Prisma schemas
├── agent_service/    # Python AI assistant
├── scripts/          # SJSU data import
├── public/           # Static assets and home page animation
└── docker-compose.yml
```

## Quickstart

Use Node.js 24+, Python 3.11+, and Docker Compose. Run these commands in Bash or Git Bash on Windows. Use `python3` to create the virtual environment if your system has no `python` command.

```bash
# 1. Install
git clone https://github.com/mthinhngn/cmpe131.git
cd cmpe131
npm ci
npm --prefix api ci
python -m venv .venv
source .venv/bin/activate  # On Windows, use source .venv/Scripts/activate instead.
python -m pip install -r agent_service/requirements.txt -r scripts/requirements-import.txt

# 2. Copy the local environment files
cp .env.example .env
cp api/.env.example api/.env

# 3. Set up the databases and load the included SJSU requirements
docker compose up -d --wait postgres users-postgres
(cd api && npm run clients:generate && npx prisma migrate deploy && npm run users:migrate && npm run prisma:seed)
python -B -m scripts.import_requirements --write

# 4. Start the app
npm run dev:all
```

Open http://localhost:5175. The seed includes Computer Engineering and Software Engineering. To plan without signing in, choose your major under **Account → Guest workspace**. Browsing and manual planning work without AI keys.

### Add more SJSU data

Run the import commands from the repo root with the virtual environment activated.

Import the public Fall 2026 through Spring 2027 schedules, then rebuild requirement matches from the imported sections. These commands need access to SJSU. If a download fails, you can keep using the seeded app and rerun the import later.

```bash
python scripts/import_sjsu.py --schedules-only --write-db
python -B -m scripts.import_requirements --write
```

To add the full major directory and roadmaps, run the collectors in order. If a collector fails, rerun it before continuing.

```bash
npx playwright install chromium --only-shell
node scripts/collect_sjsu_programs.mjs
node scripts/collect_sjsu_roadmaps.mjs
node scripts/collect_sjsu_program_courses.mjs
python scripts/import_sjsu_programs.py --write-db
python scripts/import_sjsu_programs.py --elective-source api/prisma/data/technical-electives-2026-2027.json --write-db
python -B -m scripts.import_requirements --write
```

### Enable the AI assistant

Set `OPENAI_API_KEY` in `.env` and restart the app. `GROQ_API_KEY` is optional; without it, Course Action/calendar helper calls fall back to the OpenAI small model. Set `TAVILY_API_KEY` only to enable live web search. After importing SJSU data, you can build the assistant's semantic catalog index with paid OpenAI embeddings.

```bash
python scripts/build_kimi_catalog.py --embed
```

### Run services individually

Activate the virtual environment in the terminal that runs the assistant.

```bash
docker compose up -d postgres users-postgres   # databases
npm --prefix api run dev                       # API
npm run agent:dev                              # assistant
npm run dev -- --port 5175 --strictPort        # frontend
```

## Documentation

| Doc | Topic |
|---|---|
| [PRODUCT.md](PRODUCT.md) | Product behavior |
| [DESIGN.md](DESIGN.md) | Visual design |
| [IMPLEMENTATION.md](IMPLEMENTATION.md) | Change notes |
