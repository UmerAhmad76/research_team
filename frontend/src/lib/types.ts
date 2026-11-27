// Mirrors the FastAPI response models. Money values arrive as strings.
export type RunStatus = 'pending' | 'running' | 'completed' | 'failed' | 'cancelled'

export interface Run {
  id: string
  goal: string
  status: RunStatus
  budget_usd: string
  max_steps: number
  steps_used: number
  tokens_in: number
  tokens_out: number
  cost_usd: string
  created_at: string
  updated_at: string
}

export interface Task {
  id: string
  title: string
  description: string
  depends_on: string[] | null
  status: 'pending' | 'running' | 'completed' | 'failed'
  output: string | null
}

export interface Source {
  id: string | number
  task_id: string | null
  url: string
  title: string | null
  snippet: string | null
}

export interface Report {
  version: number
  content_md: string
  critic_score: number | null
  critic_feedback: string | null
}

export interface RunDetail extends Run {
  tasks: Task[]
  sources: Source[]
  reports: Report[]
  evaluation: { success_rate: string; total_cost_usd: string; cost_per_task: string } | null
}

export interface TraceEvent {
  id: string | number
  step_index: number
  agent_name: string
  event_type: string
  input_payload: Record<string, unknown> | null
  output_payload: Record<string, unknown> | null
  model_used: string | null
  tokens_in: number | null
  tokens_out: number | null
  cost_usd: string | null
  latency_ms: number | null
  created_at: string
}

export const TERMINAL_EVENTS = new Set(['run_completed', 'run_failed', 'run_cancelled'])
export const isActive = (status: RunStatus) => status === 'pending' || status === 'running'
