# Architecture

```text
React app ──HTTP──> FastAPI ──> background run (LangGraph)
    ▲                  │              │
    │                  │        ExecutionGuard ──> Anthropic / Tavily / web pages
    │                  │              │
    │                  ▼              ▼
    └──SSE──── listener <──NOTIFY── PostgreSQL (trace_events and results)
```

## A run, step by step

1. `POST /runs` saves a `pending` run and starts it as a background task.
2. The planner creates tasks and their dependencies.
3. Researchers run ready tasks together, in waves. Each task's findings and sources are
   saved when it finishes. Tasks that depend on a failed task are skipped. If no task
   succeeds, the run fails.
4. The writer creates a report from the findings. The source list is built in code.
5. The critic scores it. The run ends when the score reaches the pass mark or the
   version limit; otherwise the writer revises.
6. The run gets its final status, is evaluated, and records a final event.

## ExecutionGuard

Every model call and tool call goes through it.

- Checks run status, budget and step count first.
- Reserves a step, and for model calls an estimated maximum cost, so parallel calls
  cannot all use the same remaining budget.
- Tries temporary model errors 3 times by default, then moves to the fallback model.
  A "model not found" error moves at once. If the main model does not fit the remaining
  budget, the fallback is used when it fits.
- Does not fall back after safety refusals, cut-off answers, bad requests or key errors.
- Records usage, cost and result as a trace event.

The database trigger updates step, token and cost totals on `runs`. Python only reads them.

## Live updates

A trigger sends `NOTIFY` for each new trace event. One dedicated connection listens,
loads the row and passes it to that run owner's open streams. Streams reload from the
database when they detect a gap or the listener reconnects.

## Security

- The app connects as `research_app` and refuses superuser or `BYPASSRLS` roles.
- Queries for run data are filtered by user.
- The page fetcher allows only public HTTP and HTTPS addresses and rechecks redirects.
- Web text is marked as untrusted in prompts. This lowers, but does not remove, the risk
  of prompt injection.
- The frontend does not render raw HTML or images from reports.

## Evaluation

`success_rate` is completed tasks divided by planned tasks (0 to 1). `cost_per_task` is
total model cost divided by planned tasks. Neither measures report quality.
