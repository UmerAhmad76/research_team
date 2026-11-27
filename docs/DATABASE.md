# Database contract

The database is created separately. This repository contains **no schema or migrations**.
This page lists what the backend code expects. It is not a substitute for your schema,
and the bundled tests do not check it.

## Tables

| Table | Columns used |
|---|---|
| `users` | `id`, `email`, `password_hash`, `created_at` |
| `runs` | `id`, `user_id`, `goal`, `status`, `budget_usd`, `max_steps`, `steps_used`, `tokens_in`, `tokens_out`, `cost_usd`, `created_at`, `updated_at` |
| `tasks` | `id`, `run_id`, `title`, `description`, `depends_on` (`uuid[]`), `status`, `output`, `created_at` |
| `trace_events` | `id`, `run_id`, `step_index`, `agent_name`, `event_type`, `input_payload` and `output_payload` (`jsonb`), `model_used`, `tokens_in`, `tokens_out`, `cost_usd`, `latency_ms`, `created_at` |
| `sources` | `id`, `run_id`, `task_id`, `url`, `title`, `snippet`, `created_at` |
| `report_versions` | `id`, `run_id`, `version`, `content_md`, `critic_score`, `critic_feedback`, `created_at` |
| `evaluations` | `id`, `run_id`, `success_rate`, `total_cost_usd`, `cost_per_task`, `created_at` |

View: `eval_summary`, which must have a `user_id` column.

## Expectations

- User, run and task IDs are UUIDs.
- The database fills in IDs (Python supplies task IDs) and `created_at`.
- `runs.updated_at` and the run counters have suitable defaults. Counters start at 0.
- Run statuses: `pending`, `running`, `completed`, `failed`, `cancelled`.
- Task statuses: `pending`, `running`, `completed`, `failed`.
- `trace_events` has `UNIQUE (run_id, step_index)`.
- `sources` has no duplicate `(run_id, url)`; inserts use `ON CONFLICT DO NOTHING`, so a
  unique constraint is needed to enforce this.
- Cost columns have enough decimal places for small amounts (8 are recommended).

## Triggers on `trace_events`

After each insert, the database must:

1. Add 1 to `runs.steps_used`, and add the event's tokens and cost to the run totals.
2. Run `pg_notify('trace_events_channel', NEW.id::text)`.

## Access needed by `research_app`

| Object | Access |
|---|---|
| `users`, `trace_events`, `sources`, `evaluations` | `SELECT`, `INSERT` |
| `runs`, `tasks`, `report_versions` | `SELECT`, `INSERT`, `UPDATE` |
| `eval_summary` | `SELECT` |

Also grant schema usage and any sequence access your ID columns need. The counter
trigger must be able to update `runs`.

The app does not set a per-user database session variable. If you use row-level
security, check that your policies work without one, or change the code to set it.

## Compare with your database

This exports structure only, with no row data. Review the file before sharing it.

```bash
pg_dump --schema-only -U postgres -d YOUR_DATABASE -f schema.sql
```
