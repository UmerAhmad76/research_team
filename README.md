# Multi-Agent Research Team

Ask a research question and watch four AI agents answer it. The result is a Markdown
report with numbered sources, a critic score and a step-by-step record of the work.

```text
Planner  ->  Researchers (in parallel)  ->  Writer  <->  Critic  ->  Report
```

## Features

- **Task planning:** the question is split into tasks with dependencies.
- **Parallel research:** up to 4 researchers work at once. Finished work is saved even if another task fails.
- **Review loop:** the writer revises until the critic scores 8 out of 10, for at most 3 versions.
- **Limits:** each run has a budget and a step limit. Calls fall back to a cheaper model when needed.
- **Live view:** each agent step appears as it happens, and finished runs can be replayed.
- **Accounts:** users can read only their own runs.

## Tech stack

| Part | Tools |
|---|---|
| Backend | Python 3.11+, FastAPI, LangGraph, asyncpg, Anthropic SDK |
| Database | PostgreSQL (native, with `LISTEN/NOTIFY`) |
| Frontend | React, TypeScript, Vite |
| Search | Tavily API |

## Project layout

```text
research-team/
├── backend/     FastAPI app, agents and tests
├── frontend/    React web app
└── docs/        API, architecture and database notes
```

## Before you start

- Python 3.11 or newer
- Node.js 20.19+ or 22.12+
- PostgreSQL with the project's tables, view and triggers already created. This repository
  does **not** include them or any migrations. See [docs/DATABASE.md](docs/DATABASE.md).
- An [Anthropic API key](https://platform.claude.com) and a [Tavily API key](https://app.tavily.com)

## Setup

### 1. Backend

Windows (PowerShell), from the project folder:

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
if (!(Test-Path .env)) { copy .env.example .env }
```

macOS or Linux:

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp -n .env.example .env
```

Fill in `.env` (see [backend/README.md](backend/README.md)), then start the server:

```bash
uvicorn app.main:app --reload
```

It is ready when the log shows `Application startup complete`. Interactive API docs are
at <http://127.0.0.1:8000/docs>.

### 2. Frontend

In a second terminal, from the project folder:

```bash
cd frontend
npm install
npm run dev
```

If `frontend/.env` does not exist, the app uses `http://127.0.0.1:8000` as the backend.
To change it, copy `.env.example` to `.env`.

Open <http://localhost:3000>. Use `localhost`, not `127.0.0.1`, because the backend's
default CORS setting allows only that address.

## Using the app

1. Create an account.
2. Write a question. For a first run, keep the budget small (the form starts at $0.25).
3. Select **Start research** and follow the steps on the team activity board.
4. Read the report, check the critic's feedback and open the sources.

Check important claims against the sources. A passing critic score does not prove that a
report is correct.

## Tests

```bash
cd backend
python -m pytest
```

The tests use in-memory stand-ins, so they need no database or API keys. They do not
test your database schema or the real Anthropic and Tavily APIs. The frontend has no
test suite in this repository; `npm run build` type-checks and builds it.

## Troubleshooting

| Problem | What to do |
|---|---|
| `API key must not be empty` | Fill in both API keys in `backend/.env`, then restart the server. Windows or shell environment variables with the same names override the file. |
| `DATABASE_URL must connect as the 'research_app' role` | Use `research_app` as the user in the URL, not `postgres`. |
| Frontend says it can't reach the server | Check that the backend is running and open the app at `http://localhost:3000`. |
| Many red lines on JSX in VS Code | Run `npm install` in `frontend`, then **TypeScript: Restart TS Server**. |
| PowerShell blocks `npm.ps1` | Use `npm.cmd` instead of `npm`. |
| A run stops early | Read the message on the run page. Check its budget, step limit and the backend log. |
| Search or page steps fail | Check the Tavily key. Some pages cannot be read; search snippets are then used. |

## Known limits

- Run one backend process only. Budget reservations, step locks, live updates and the
  active-run limit are held in memory.
- Restarting the backend interrupts active runs. They do not resume. After a crash or
  database outage, a run can stay `pending` or `running`.
- The budget uses estimates and is not a guaranteed cap. It excludes Tavily fees.
- There is no cancel endpoint and no rate limiting.

## Before public deployment

- Add rate limits for registration, login and run creation.
- Serve both apps over HTTPS and add a Content-Security-Policy to the frontend.
- Restrict `CORS_ORIGINS` to your own address.
- Block the backend from reaching private network addresses with a firewall, in addition
  to the checks in the page fetcher.
- Run without `--reload`.
- Add a job queue and recovery for unfinished runs.

## Documentation

- [API reference](docs/API.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Database contract](docs/DATABASE.md)
- [Backend settings](backend/README.md)
- [Frontend notes](frontend/README.md)
