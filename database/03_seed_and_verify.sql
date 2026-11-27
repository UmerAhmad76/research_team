DELETE FROM users WHERE email = 'demo@example.com';   -- cascades to all demo data

WITH u AS (
    INSERT INTO users (email, password_hash, full_name)
    VALUES ('demo@example.com', 'DEV_ONLY_NOT_A_REAL_HASH', 'Demo User')
    RETURNING id
), r AS (
    INSERT INTO runs (user_id, goal, status, started_at)
    SELECT id, 'Compare vector databases for RAG workloads', 'running', now() FROM u
    RETURNING id
), t AS (
    INSERT INTO tasks (run_id, agent_role, title, instruction, status)
    SELECT id, 'researcher', 'Survey pgvector vs Qdrant', 'Find benchmarks and tradeoffs', 'succeeded' FROM r
    RETURNING id, run_id
), ev AS (
    INSERT INTO trace_events (run_id, task_id, step_index, agent_role, event_type,
                              model, tokens_in, tokens_out, cost_usd, latency_ms)
    SELECT run_id, id, 0, 'planner',    'llm_call',  'claude-sonnet-4-6', 800, 300, 0.0069, 2100 FROM t
    UNION ALL
    SELECT run_id, id, 1, 'researcher', 'tool_call', NULL,                  0,   0,   0.0020, 900  FROM t
    UNION ALL
    SELECT run_id, id, 2, 'researcher', 'llm_call',  'claude-haiku-4-5',   1500, 400, 0.0031, 1700 FROM t
    RETURNING run_id
)
INSERT INTO evaluations (run_id, succeeded, quality_score, cost_usd, steps_used, duration_ms)
SELECT DISTINCT run_id, true, 0.86, 0.0120, 3, 4700 FROM ev;

-- ---- Verification (expect: steps_used=3, tokens_in=2300, cost≈0.0120) --
SELECT id, status, steps_used, tokens_in, tokens_out, cost_usd FROM runs;
SELECT * FROM eval_summary;