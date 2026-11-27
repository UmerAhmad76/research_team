# Backend

Setup and run commands are in the [main README](../README.md). Run them from this folder.

## Folders

| Folder | Contents |
|---|---|
| `app/api` | Routes and login check |
| `app/agents` | Planner, researcher, writer and critic prompts |
| `app/graph` | LangGraph workflow and saving of results |
| `app/guards` | Limits, retries, fallback and cost for every call |
| `app/tracing` | Step records, live listener and replay |
| `app/tools` | Tavily search and safe page fetcher |
| `app/evals` | Task completion and cost per task |
| `app/db`, `app/core` | Database access, settings, security, logging |

## Settings (`.env`)

Never commit or share `.env`.

### Required

| Setting | Notes |
|---|---|
| `DATABASE_URL` | `postgresql://research_app:PASSWORD@localhost:5432/DATABASE`. URL-encode special characters (`@` is `%40`). |
| `JWT_SECRET_KEY` | At least 64 bytes. Generate: `python -c "import secrets; print(secrets.token_urlsafe(64))"` |
| `ANTHROPIC_API_KEY` | From the Claude Console |
| `TAVILY_API_KEY` | From the Tavily dashboard |

### Common optional settings

| Setting | Default | Meaning |
|---|---|---|
| `CORS_ORIGINS` | `["http://localhost:3000"]` | JSON list of allowed frontend addresses |
| `PRIMARY_MODEL` | `claude-sonnet-5-5` | Main model |
| `FALLBACK_MODEL` | `claude-haiku-5-5` | Used after temporary failures, when the main model is unavailable, or when it does not fit the budget |
| `DEFAULT_BUDGET_USD` / `MAX_BUDGET_USD` | `1.00` / `10.00` | Budget per run |
| `DEFAULT_MAX_STEPS` / `MAX_STEPS_LIMIT` | `60` / `200` | Steps per run |
| `MAX_ACTIVE_RUNS_PER_USER` | `2` | Per server process |
| `RESEARCHER_CONCURRENCY` | `4` | Researchers working at once |
| `CRITIC_PASS_SCORE` | `8.0` | Score needed to pass |
| `MAX_REPORT_VERSIONS` | `3` | Most drafts per run |
| `LOG_LEVEL` | `INFO` | Logging detail |

All other settings and their defaults are in `.env.example`.

Model prices are in `app/core/config.py` (`MODEL_PRICING`), as checked on 2026-11-26.
Update them when prices change. A new model needs a price entry before the app will start.

Trace records in the database contain prompts, model output and search queries. Limit
who can read the database, and decide how long to keep these records.
