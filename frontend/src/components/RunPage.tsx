import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, api } from '../lib/api'
import { failureMessage, money, statusLabel, when } from '../lib/format'
import { followRun, type Connection } from '../lib/stream'
import { isActive, type RunDetail, type TraceEvent } from '../lib/types'
import { Activity, Sources, Tasks } from './Panels'
import RelayBoard from './RelayBoard'
import ReportView from './ReportView'

const TABS = ['Report', 'Tasks', 'Sources', 'Activity'] as const
type Tab = (typeof TABS)[number]

export default function RunPage({ runId, onChange }: { runId: string; onChange: () => void }) {
  const [run, setRun] = useState<RunDetail | null>(null)
  const [events, setEvents] = useState<TraceEvent[]>([])
  const [connection, setConnection] = useState<Connection>('closed')
  const [error, setError] = useState<{ message: string; missing: boolean } | null>(null)
  const [tab, setTab] = useState<Tab>('Report')
  const [attempt, setAttempt] = useState(0)
  const sequence = useRef(0)

  const load = useCallback(async (signal?: AbortSignal) => {
    const ticket = ++sequence.current
    const next = await api.getRun(runId, signal)
    // Ignore a slow, older response that arrives after a newer one.
    if (ticket === sequence.current && !signal?.aborted) setRun(next)
    return next
  }, [runId])

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    let pending: number | undefined
    let poll: number | undefined
    const quietReload = () => void load(signal).catch(() => {})

    async function start() {
      setError(null)
      const first = await load(signal)
      if (!isActive(first.status)) {
        const timeline = await api.replay(runId, signal)
        if (!signal.aborted) setEvents(timeline.events)
        return
      }
      poll = window.setInterval(quietReload, 5000)
      await followRun(runId, (event) => {
        setEvents((current) =>
          current.some((e) => e.step_index === event.step_index) ? current : [...current, event])
        // Batch refreshes; tasks and reports are saved just after their trace event.
        pending ??= window.setTimeout(() => { pending = undefined; quietReload() }, 700)
      }, setConnection, signal)
      if (signal.aborted) return
      clearInterval(poll)
      await load(signal)
      onChange()
    }

    start().catch((caught: ApiError) => {
      if (!signal.aborted) setError({ message: caught.message, missing: caught.status === 404 || caught.status === 422 })
    })
    return () => { controller.abort(); clearInterval(poll); clearTimeout(pending) }
  }, [runId, load, onChange, attempt])

  if (error && !run) {
    return (
      <div className="page narrow">
        <h1>{error.missing ? 'Run not found' : "Couldn't open this run"}</h1>
        <p className="note error" role="alert">{error.missing ? 'It may belong to another account. Choose a run from your list.' : error.message}</p>
        {!error.missing && <button className="button" onClick={() => setAttempt(attempt + 1)}>Try again</button>}
      </div>
    )
  }
  if (!run) return <div className="page"><p className="note">Loading the run</p></div>

  const active = isActive(run.status)
  const spent = Math.max(Number(run.cost_usd), events.reduce((sum, e) => sum + Number(e.cost_usd ?? 0), 0))
  const steps = Math.max(run.steps_used, events.at(-1)?.step_index ?? 0)
  const final = events.find((e) => e.event_type === 'run_completed')?.output_payload
  const unpassed = run.status === 'completed' && final?.critic_passed === false

  return (
    <div className="page">
      <header className="run-head">
        <p className={`status ${run.status}`} role="status">
          <span className={`dot ${run.status}`} aria-hidden="true" />
          {statusLabel[run.status]}
          {active && connection === 'reconnecting' && <span className="note">Connection lost. Reconnecting.</span>}
        </p>
        <h1 className={run.goal.length > 140 ? 'goal long' : 'goal'}>{run.goal}</h1>
        <p className="note">Started {when(run.created_at)}</p>
        <div className="meters">
          <Meter label="Budget used" value={spent} max={Number(run.budget_usd)} text={`${money(spent)} of ${money(run.budget_usd, 2)}`} />
          <Meter label="Steps used" value={steps} max={run.max_steps} text={`${steps} of ${run.max_steps}`} />
          <dl className="facts">
            <div><dt>Tasks done</dt><dd>{run.tasks.filter((t) => t.status === 'completed').length} of {run.tasks.length}</dd></div>
            <div><dt>Sources</dt><dd>{run.sources.length}</dd></div>
          </dl>
        </div>
        {!active && steps > run.max_steps && <p className="note">The count includes the closing status step, which is recorded even after the limit.</p>}
        {run.status === 'failed' && events.length > 0 && <p className="banner danger" role="alert">{failureMessage(events)}</p>}
        {unpassed && <p className="banner warn">The report is finished, but it did not pass review. Read the critic's feedback before relying on it.</p>}
        {error && <p className="banner danger" role="alert">{error.message} <button className="link" onClick={() => setAttempt(attempt + 1)}>Try again</button></p>}
      </header>

      <RelayBoard events={events} live={active} />

      <div className="tabs" role="tablist" aria-label="Run details">
        {TABS.map((name) => (
          <button key={name} role="tab" id={`tab-${name}`} aria-selected={tab === name} aria-controls="tab-panel"
            tabIndex={tab === name ? 0 : -1} onClick={() => setTab(name)}
            onKeyDown={(e) => {
              const move = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0
              if (!move) return
              const next = TABS[(TABS.indexOf(name) + move + TABS.length) % TABS.length]
              setTab(next)
              document.getElementById(`tab-${next}`)?.focus()
            }}>
            {name}
          </button>
        ))}
      </div>
      <div id="tab-panel" role="tabpanel" aria-labelledby={`tab-${tab}`}>
        {tab === 'Report' && <ReportView reports={run.reports} active={active} />}
        {tab === 'Tasks' && <Tasks tasks={run.tasks} active={active} />}
        {tab === 'Sources' && <Sources sources={run.sources} tasks={run.tasks} active={active} />}
        {tab === 'Activity' && <Activity events={events} />}
      </div>
    </div>
  )
}

function Meter({ label, value, max, text }: { label: string; value: number; max: number; text: string }) {
  const percent = max > 0 ? Math.min(100, (value / max) * 100) : 0
  return (
    <div className="meter">
      <span className="meter-label">{label}</span>
      <span className="meter-text">{text}</span>
      <div className="meter-track" role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={max} aria-valuenow={Math.min(value, max)} aria-valuetext={text}>
        <div className={percent >= 80 ? 'meter-fill high' : 'meter-fill'} style={{ width: `${percent}%` }} />
      </div>
    </div>
  )
}
