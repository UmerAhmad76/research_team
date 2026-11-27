import { useEffect, useRef, useState } from 'react'
import { LANES, criticScore, describeEvent, money } from '../lib/format'
import type { TraceEvent } from '../lib/types'

const shape = (type: string) =>
  type.endsWith('error') || type === 'run_failed' ? 'failed'
    : type === 'llm_call' ? 'model' : type === 'tool_call' ? 'tool' : 'milestone'

/** One lane per agent. Each recorded step sits in its own column, in step_index order. */
export default function RelayBoard({ events, live }: { events: TraceEvent[]; live: boolean }) {
  const [selected, setSelected] = useState<number | null>(null)
  const [cursor, setCursor] = useState<number | null>(null) // replay position
  const [playing, setPlaying] = useState(false)
  const scroller = useRef<HTMLDivElement>(null)
  const last = events.at(-1)?.step_index ?? 0
  const visibleTo = cursor ?? last
  const chosen = events.find((e) => e.step_index === selected && e.step_index <= visibleTo)

  useEffect(() => {
    const box = scroller.current
    if (box && live) box.scrollLeft = box.scrollWidth
  }, [last, live])

  useEffect(() => {
    if (!playing) return
    const timer = setInterval(() => setCursor((value) => Math.min((value ?? 0) + 1, last)), 220)
    return () => clearInterval(timer)
  }, [playing, last])
  useEffect(() => { if (playing && cursor === last) setPlaying(false) }, [playing, cursor, last])

  useEffect(() => {
    if (cursor === null) return
    scroller.current?.querySelector(`[data-step="${cursor}"]`)?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [cursor])

  function select(step: number, focus = false) {
    setSelected(step)
    if (focus) scroller.current?.querySelector<HTMLButtonElement>(`[data-step="${step}"]`)?.focus()
  }

  return (
    <section className="board" aria-label="Team activity by step">
      <div className="board-head">
        <h2>Team activity</h2>
        <ul className="legend" aria-label="Mark shapes">
          <li><i className="mark model" />Model call</li>
          <li><i className="mark tool" />Search or page</li>
          <li><i className="mark failed" />Failed</li>
        </ul>
        {!live && events.length > 1 && (
          <div className="replay">
            <button className="button small" onClick={() => {
              if (playing) return setPlaying(false)
              if (cursor === null || cursor >= last) setCursor(0)
              setPlaying(true)
            }}>{playing ? 'Pause' : 'Replay'}</button>
            <input type="range" min={0} max={last} value={visibleTo} aria-label="Replay position (step)"
              onChange={(e) => { setPlaying(false); setCursor(Number(e.target.value)) }} />
            <span className="note">Step {visibleTo} of {last}</span>
          </div>
        )}
      </div>
      {events.length === 0 ? (
        <p className="empty">{live ? 'Waiting for the first step.' : 'No steps were recorded.'}</p>
      ) : (
        <div className="board-body">
          <div className="lane-names" aria-hidden="true">
            {LANES.map((lane) => <span key={lane.key} className={`agent-${lane.key}`}>{lane.label}</span>)}
          </div>
          <div className="board-scroll" ref={scroller}>
            <div className="grid" style={{ gridTemplateColumns: `repeat(${Math.max(last, 24)}, minmax(1.5rem, 1fr))` }}>
              {LANES.map((lane, row) => <div key={lane.key} className="lane-line" style={{ gridRow: row + 1 }} />)}
              {events.filter((e) => e.step_index <= visibleTo).map((event) => {
                const lane = Math.max(0, LANES.findIndex((l) => l.key === event.agent_name))
                const score = criticScore(event)
                const label = `Step ${event.step_index}, ${LANES[lane].label}: ${describeEvent(event)}`
                return (
                  <button key={event.step_index} data-step={event.step_index}
                    className={`cell agent-${LANES[lane].key}${selected === event.step_index ? ' selected' : ''}${live && event.step_index === last ? ' newest' : ''}`}
                    style={{ gridRow: lane + 1, gridColumn: event.step_index }}
                    aria-label={label} title={label} aria-pressed={selected === event.step_index}
                    onClick={() => select(event.step_index)}
                    onKeyDown={(e) => {
                      const move = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0
                      if (!move) return
                      e.preventDefault()
                      const target = event.step_index + move
                      if (target >= 1 && target <= visibleTo) select(target, true)
                    }}>
                    <i className={`mark ${shape(event.event_type)}`} />
                    {score !== null && <span className="score">{score}</span>}
                  </button>
                )
              })}
            </div>
          </div>
        </div>
      )}
      {last > 8 && <p className="note scroll-hint">Swipe the board sideways to see all {last} steps.</p>}
      {chosen ? <StepDetail event={chosen} onClose={() => setSelected(null)} />
        : events.length > 0 && <p className="board-latest" aria-live="polite">
            {describeEvent(events.filter((e) => e.step_index <= visibleTo).at(-1) ?? events[0])}
            <span className="note"> Select a mark to inspect it.</span>
          </p>}
    </section>
  )
}

function StepDetail({ event, onClose }: { event: TraceEvent; onClose: () => void }) {
  return (
    <div className="step-detail">
      <div className="step-title">
        <h3>Step {event.step_index}: {describeEvent(event)}</h3>
        <button className="link" onClick={onClose}>Close</button>
      </div>
      <dl className="facts">
        {event.model_used && <div><dt>Model</dt><dd>{event.model_used}</dd></div>}
        {event.model_used && <div><dt>Tokens in / out</dt><dd>{event.tokens_in} / {event.tokens_out}</dd></div>}
        <div><dt>Cost</dt><dd>{money(event.cost_usd, 6)}</dd></div>
        <div><dt>Time taken</dt><dd>{((event.latency_ms ?? 0) / 1000).toFixed(1)} s</dd></div>
      </dl>
      {([['What went in', event.input_payload], ['What came out', event.output_payload]] as const).map(([title, payload]) => (
        <details key={title}>
          <summary>{title}</summary>
          <pre tabIndex={0}>{JSON.stringify(payload, null, 2)}</pre>
        </details>
      ))}
    </div>
  )
}
