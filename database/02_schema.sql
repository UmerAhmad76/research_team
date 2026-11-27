-- Define tables, views, triggers, notifications, counters, and grants here.

-- =====================================================================
-- STEP 2 of 3 :: Multi-agent Research Team :: core schema
-- Connect to the "research_team" database, open Query Tool, run all.
-- Requires PostgreSQL 13+ (gen_random_uuid is built in).
-- Tables: users, runs, tasks, trace_events, sources,
--         report_versions, evaluations  +  view eval_summary
-- =====================================================================

BEGIN;

-- ---------- helper: keep updated_at fresh -----------------------------
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$;

-- ---------- users: we own authentication now (JWT issued by FastAPI) --
CREATE TABLE users (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email         text NOT NULL CHECK (position('@' IN email) > 1),
    password_hash text NOT NULL,                       -- bcrypt hash, never plaintext
    full_name     text,
    is_active     boolean NOT NULL DEFAULT true,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);
-- case-insensitive uniqueness without needing the citext extension
CREATE UNIQUE INDEX users_email_lower_uq ON users (lower(email));
CREATE TRIGGER users_updated_at BEFORE UPDATE ON users
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ---------- runs: one row per research request ------------------------
CREATE TABLE runs (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id         uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    goal            text NOT NULL CHECK (char_length(goal) BETWEEN 5 AND 4000),
    status          text NOT NULL DEFAULT 'queued'
                    CHECK (status IN ('queued','running','succeeded','partial','failed','cancelled')),
    -- guardrails enforced by the orchestrator before every step
    max_steps       int NOT NULL DEFAULT 40 CHECK (max_steps BETWEEN 1 AND 500),
    budget_usd      numeric(10,4) NOT NULL DEFAULT 1.00 CHECK (budget_usd > 0),
    -- live counters: maintained by trigger on trace_events (single source of truth)
    steps_used      int NOT NULL DEFAULT 0 CHECK (steps_used >= 0),
    tokens_in       bigint NOT NULL DEFAULT 0,
    tokens_out      bigint NOT NULL DEFAULT 0,
    cost_usd        numeric(12,6) NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
    final_report_md text,
    error           text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    started_at      timestamptz,
    finished_at     timestamptz
);
CREATE INDEX runs_user_created_idx ON runs (user_id, created_at DESC);
CREATE INDEX runs_active_idx       ON runs (status) WHERE status IN ('queued','running');
CREATE TRIGGER runs_updated_at BEFORE UPDATE ON runs
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ---------- tasks: planner output = DAG of sub-tasks ------------------
CREATE TABLE tasks (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id      uuid NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    agent_role  text NOT NULL CHECK (agent_role IN ('planner','researcher','writer','critic')),
    title       text NOT NULL,
    instruction text NOT NULL,
    depends_on  uuid[] NOT NULL DEFAULT '{}',          -- DAG edges; empty = runnable now
    status      text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','running','succeeded','failed','skipped')),
    attempts    int NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    output      jsonb,                                  -- partial results survive failures
    error       text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX tasks_run_status_idx ON tasks (run_id, status);
CREATE TRIGGER tasks_updated_at BEFORE UPDATE ON tasks
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ---------- trace_events: append-only, enables full replay ------------
CREATE TABLE trace_events (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id      uuid NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    task_id     uuid REFERENCES tasks(id) ON DELETE SET NULL,
    step_index  int NOT NULL CHECK (step_index >= 0),   -- global order inside a run
    agent_role  text NOT NULL,
    event_type  text NOT NULL
                CHECK (event_type IN ('llm_call','tool_call','decision','retry',
                                      'fallback','budget_stop','error','state_snapshot')),
    input       jsonb,                                  -- exact prompt/tool args
    output      jsonb,
    model       text,
    tokens_in   int NOT NULL DEFAULT 0 CHECK (tokens_in  >= 0),
    tokens_out  int NOT NULL DEFAULT 0 CHECK (tokens_out >= 0),
    cost_usd    numeric(12,6) NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
    latency_ms  int CHECK (latency_ms >= 0),
    error       text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, step_index)
);
CREATE INDEX trace_events_task_idx ON trace_events (task_id);

-- ---------- sources: what researcher agents found ---------------------
CREATE TABLE sources (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id     uuid NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    task_id    uuid REFERENCES tasks(id) ON DELETE SET NULL,
    url        text NOT NULL,
    title      text,
    snippet    text,
    relevance  real CHECK (relevance BETWEEN 0 AND 1),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, url)                                -- dedupe across parallel researchers
);
CREATE INDEX sources_task_idx ON sources (task_id);

-- ---------- report_versions: writer drafts + critic verdicts ----------
CREATE TABLE report_versions (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id          uuid NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    version         int NOT NULL CHECK (version >= 1),
    content_md      text NOT NULL,
    critic_score    real CHECK (critic_score BETWEEN 0 AND 1),
    critic_feedback text,
    accepted        boolean NOT NULL DEFAULT false,
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, version)
);

-- ---------- evaluations: success rate + cost per task -----------------
CREATE TABLE evaluations (
    run_id        uuid PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,
    succeeded     boolean NOT NULL,
    quality_score real CHECK (quality_score BETWEEN 0 AND 1),
    cost_usd      numeric(12,6) NOT NULL CHECK (cost_usd >= 0),
    steps_used    int NOT NULL,
    duration_ms   bigint,
    retries       int NOT NULL DEFAULT 0,
    fallbacks     int NOT NULL DEFAULT 0,
    created_at    timestamptz NOT NULL DEFAULT now()
);

-- ---------- dashboard KPIs per user -----------------------------------
CREATE VIEW eval_summary AS
SELECT
    r.user_id,
    count(*)                                         AS total_runs,
    avg(CASE WHEN e.succeeded THEN 1.0 ELSE 0 END)   AS success_rate,
    avg(e.cost_usd)                                  AS avg_cost_per_task,
    avg(e.quality_score)                             AS avg_quality,
    avg(e.duration_ms)                               AS avg_duration_ms
FROM evaluations e
JOIN runs r ON r.id = e.run_id
GROUP BY r.user_id;

-- =====================================================================
-- Automation: counters + live streaming (replaces Supabase Realtime)
-- =====================================================================

-- On every trace event: (1) add tokens/cost/steps to the parent run so the
-- budget guard reads one consistent number, (2) NOTIFY listeners.
-- NOTIFY payloads max out at 8000 bytes, so we send ids only; the backend
-- fetches the full row.
CREATE OR REPLACE FUNCTION trace_events_after_insert()
RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE runs
       SET steps_used = steps_used
                        + CASE WHEN NEW.event_type IN ('llm_call','tool_call') THEN 1 ELSE 0 END,
           tokens_in  = tokens_in  + NEW.tokens_in,
           tokens_out = tokens_out + NEW.tokens_out,
           cost_usd   = cost_usd   + NEW.cost_usd
     WHERE id = NEW.run_id;

    PERFORM pg_notify('trace_events',
        json_build_object('run_id', NEW.run_id, 'id', NEW.id,
                          'step_index', NEW.step_index)::text);
    RETURN NEW;
END;
$$;
CREATE TRIGGER trace_events_counters AFTER INSERT ON trace_events
    FOR EACH ROW EXECUTE FUNCTION trace_events_after_insert();

-- Notify when a run changes status (queued -> running -> succeeded ...).
CREATE OR REPLACE FUNCTION runs_notify_status()
RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify('run_updates',
        json_build_object('run_id', NEW.id, 'status', NEW.status)::text);
    RETURN NEW;
END;
$$;
CREATE TRIGGER runs_status_notify AFTER UPDATE OF status ON runs
    FOR EACH ROW WHEN (OLD.status IS DISTINCT FROM NEW.status)
    EXECUTE FUNCTION runs_notify_status();

-- =====================================================================
-- Privileges: tables may be owned by "postgres" (if you ran this script
-- as superuser), so explicitly allow the backend role to use them.
-- No DROP/ALTER rights: the app can only read and write data.
-- =====================================================================
GRANT USAGE ON SCHEMA public TO research_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO research_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO research_app;

COMMIT;