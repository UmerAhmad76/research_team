import { LANES, describeEvent, money, safeUrl } from '../lib/format'
import type { Source, Task, TraceEvent } from '../lib/types'

const TASK_LABEL = { pending: 'Waiting', running: 'In progress', completed: 'Done', failed: 'Failed' }

/** Prerequisites first. Tasks saved together share a timestamp, so the API order is arbitrary. */
function byDependency(tasks: Task[]): Task[] {
  const byId = new Map(tasks.map((t) => [t.id, t]))
  const depth = (task: Task, seen = new Set<string>()): number => {
    if (seen.has(task.id)) return 0
    const path = new Set(seen).add(task.id)
    return Math.max(0, ...(task.depends_on ?? []).map((id) => (byId.has(id) ? 1 + depth(byId.get(id)!, path) : 0)))
  }
  return [...tasks].sort((a, b) => depth(a) - depth(b) || a.title.localeCompare(b.title))
}

export function Tasks({ tasks, active }: { tasks: Task[]; active: boolean }) {
  if (!tasks.length) return <p className="empty">{active ? 'The planner is splitting up your question.' : 'No tasks were planned.'}</p>
  const titles = new Map(tasks.map((t) => [t.id, t.title]))
  return (
    <ul className="rows">
      {byDependency(tasks).map((task) => (
        <li key={task.id}>
          <div className="row-head">
            <h3>{task.title}</h3>
            <span className={`tag ${task.status}`}>{TASK_LABEL[task.status]}</span>
          </div>
          <p>{task.description}</p>
          {!!task.depends_on?.length && <p className="note">Starts after: {task.depends_on.map((id) => titles.get(id) ?? 'another task').join(', ')}</p>}
          {task.output && <details><summary>{task.status === 'failed' ? 'Why it failed' : 'Findings'}</summary><div className="findings">{task.output}</div></details>}
        </li>
      ))}
    </ul>
  )
}

export function Sources({ sources, tasks, active }: { sources: Source[]; tasks: Task[]; active: boolean }) {
  if (!sources.length) return <p className="empty">{active ? 'Sources appear as each task finishes.' : 'No sources were saved.'}</p>
  const titles = new Map(tasks.map((t) => [t.id, t.title]))
  return (
    <>
      <p className="note">These pages came up in research. The numbers cited in the report are listed at the end of the report.</p>
      <ul className="rows">
        {sources.map((source) => (
          <li key={source.id}>
            <h3>{safeUrl(source.url)
              ? <a href={safeUrl(source.url)} target="_blank" rel="noopener noreferrer">{source.title || source.url}</a>
              : source.title || source.url}</h3>
            <p className="url">{source.url}</p>
            {source.snippet && <p>{source.snippet.slice(0, 280)}{source.snippet.length > 280 ? '…' : ''}</p>}
            {source.task_id && titles.has(source.task_id) && <p className="note">Found for: {titles.get(source.task_id)}</p>}
          </li>
        ))}
      </ul>
    </>
  )
}

export function Activity({ events }: { events: TraceEvent[] }) {
  if (!events.length) return <p className="empty">No steps recorded yet.</p>
  return (
    <div className="table-wrap" tabIndex={0}>
      <table>
        <thead><tr><th>Step</th><th>Agent</th><th>What happened</th><th>Cost</th><th>Time</th></tr></thead>
        <tbody>
          {events.map((event) => (
            <tr key={event.step_index}>
              <td>{event.step_index}</td>
              <td><span className={`agent-name agent-${event.agent_name}`}>{LANES.find((l) => l.key === event.agent_name)?.label ?? event.agent_name}</span></td>
              <td className="what">{describeEvent(event)}</td>
              <td>{Number(event.cost_usd) > 0 ? money(event.cost_usd, 5) : ''}</td>
              <td>{event.latency_ms ? `${(event.latency_ms / 1000).toFixed(1)} s` : ''}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
