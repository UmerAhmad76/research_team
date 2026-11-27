import type { RunStatus, TraceEvent } from './types'

/** Database decimals arrive as long strings such as "1.00000000000000000000". */
export const trimNumber = (text: string) =>
  /^-?\d+\.\d+$/.test(text) ? String(Number(Number(text).toFixed(4))) : text

export const money = (value: string | number | null | undefined, digits = 4) =>
  `$${Number(value ?? 0).toFixed(digits)}`

export const when = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })

export const statusLabel: Record<RunStatus, string> = {
  pending: 'Waiting to start',
  running: 'Researching',
  completed: 'Completed',
  failed: 'Stopped',
  cancelled: 'Cancelled',
}

export const LANES = [
  { key: 'planner', label: 'Planner' },
  { key: 'researcher', label: 'Researchers' },
  { key: 'writer', label: 'Writer' },
  { key: 'critic', label: 'Critic' },
  { key: 'system', label: 'Run' },
] as const

export function criticScore(event: TraceEvent): number | null {
  if (event.agent_name !== 'critic' || event.event_type !== 'llm_call') return null
  try {
    const score = JSON.parse(String(event.output_payload?.text)).score
    return typeof score === 'number' ? score : null
  } catch {
    return null // long outputs can be truncated in the trace
  }
}

export function describeEvent(event: TraceEvent): string {
  const input = event.input_payload ?? {}
  switch (event.event_type) {
    case 'run_started': return 'Run started'
    case 'run_completed': return 'Run completed'
    case 'run_failed': return 'Run stopped'
    case 'run_cancelled': return 'Run cancelled'
    case 'llm_error': return 'Model call failed'
    case 'tool_call':
    case 'tool_error': {
      const failed = event.event_type === 'tool_error'
      if (input.tool === 'tavily_search') return `${failed ? 'Search failed' : 'Searched'}: ${input.query}`
      return `${failed ? "Couldn't read" : 'Read'} ${input.url}`
    }
    default: {
      const score = criticScore(event)
      if (score !== null) return `Reviewed the draft: ${score} out of 10`
      const verbs: Record<string, string> = {
        planner: 'Planned the research', researcher: 'Worked through a task',
        writer: 'Wrote a draft', critic: 'Reviewed the draft',
      }
      return verbs[event.agent_name] ?? 'Model call'
    }
  }
}

export function failureMessage(events: TraceEvent[]): string {
  const reason = events.find((e) => e.event_type === 'run_failed')?.output_payload?.reason
  const messages: Record<string, string> = {
    budget_exceeded: 'The next step might not fit in the budget. Start a new run with a higher budget.',
    step_limit_reached: 'The run reached its step limit. Start a new run with more steps.',
    ResearchFailedError: 'No research task produced findings. Check the Tasks tab, then try a clearer question.',
    interrupted: 'The server restarted during this run. Start it again.',
  }
  if (typeof reason !== 'string') return 'The run stopped before it finished. Saved work is shown below.'
  return messages[reason] ?? `The run stopped because of an error (${reason}). Check the backend log.`
}

export const safeUrl = (url: string) => (/^https?:\/\//i.test(url) ? url : undefined)
