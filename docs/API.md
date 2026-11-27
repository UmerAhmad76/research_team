# API reference

Base URL in development: `http://127.0.0.1:8000`. The running server also has
interactive docs at `/docs`.

All routes except `/auth/*` need the header `Authorization: Bearer <token>`.
Bodies are JSON. Run costs and budgets are returned as strings to keep precision.

| Method and path | Purpose | Success |
|---|---|---|
| `POST /auth/register` | Create an account | 201 |
| `POST /auth/login` | Get an access token | 200 |
| `POST /runs` | Start a research run | 202 |
| `GET /runs?limit=20&offset=0` | List your runs (`limit` 1 to 100) | 200 |
| `GET /runs/{id}` | Run with tasks, sources, reports and evaluation | 200 |
| `GET /runs/{id}/replay` | All steps in order, with totals | 200 |
| `GET /runs/{id}/stream` | Live steps (Server-Sent Events) | 200 |
| `GET /evals` | Your rows from `eval_summary` | 200 |

## Sign in

```http
POST /auth/register
{"email": "you@example.com", "password": "at-least-8-characters"}

POST /auth/login
{"email": "you@example.com", "password": "at-least-8-characters"}
```

Passwords can be at most 72 bytes. Login returns
`{"access_token": "...", "token_type": "bearer", "expires_in": 3600}`.
There are no refresh tokens: sign in again after the token expires.

## Start a run

```http
POST /runs
{"goal": "Compare two ways to send live updates from a web server.",
 "budget_usd": "0.25",
 "max_steps": 60}
```

`goal` is 10 to 4000 characters. `budget_usd` (up to 4 decimal places) and `max_steps`
are optional and cannot exceed the server's maximums.

Run statuses: `pending`, `running`, `completed`, `failed`, `cancelled`.
`completed` does not always mean the report passed review: check `critic_passed` in the
`run_completed` event. There is currently no route to cancel a run.

## Live stream

Each message looks like this:

```text
id: 3
data: {"step_index": 3, "agent_name": "researcher", "event_type": "llm_call", ...}
```

- Earlier steps are sent first. To resume, send the `Last-Event-ID` header.
- Event types: `run_started`, `llm_call`, `llm_error`, `tool_call`, `tool_error`,
  `run_completed`, `run_failed`, `run_cancelled`.
- The stream closes after a final `run_*` event. It can also close without one, for
  example on shutdown. Check the run status, then reconnect if it is still active.
- Browser `EventSource` cannot send the Authorization header. Use `fetch` and read the
  response stream, as `frontend/src/lib/stream.ts` does.

## Errors

| Code | Meaning |
|---|---|
| 400 | Invalid `Last-Event-ID` |
| 401 | Missing, invalid or expired token, or wrong login details |
| 404 | Run does not exist or belongs to another user |
| 409 | Email is already registered |
| 422 | Invalid input, or a limit above the server maximum |
| 429 | Too many active runs |
| 503 | Server is shutting down |
