import { useState, type FormEvent } from 'react'
import { ApiError, api } from '../lib/api'

const EXAMPLES = [
  'Compare PostgreSQL LISTEN/NOTIFY with Redis pub/sub for sending live updates from a web backend.',
  'What are the main options for storing solar energy at home, and what are their trade-offs?',
  'How do teams usually test applications built on large language models? Summarise the common methods and their limits.',
]

export default function NewRun({ onCreated }: { onCreated: () => void }) {
  const [goal, setGoal] = useState('')
  const [budget, setBudget] = useState('0.25')
  const [steps, setSteps] = useState('60')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (goal.trim().length < 10) return setError('Write a question of at least 10 characters.')
    setBusy(true)
    setError('')
    try {
      const run = await api.createRun(goal.trim(), budget || undefined, steps ? Number(steps) : undefined)
      onCreated()
      window.location.hash = `/runs/${run.id}`
    } catch (caught) {
      const apiError = caught as ApiError
      setError(apiError.status === 429
        ? 'You already have the maximum number of runs in progress. Wait for one to finish.'
        : apiError.message)
      setBusy(false)
    }
  }

  return (
    <div className="page narrow">
      <h1>What should the team research?</h1>
      <form onSubmit={submit} className="ask">
        <label className="sr-only" htmlFor="goal">Research question</label>
        <textarea id="goal" rows={5} maxLength={4000} value={goal} autoFocus
          placeholder="Be specific: the topic, what you want compared, and any limits such as dates or region."
          onChange={(e) => setGoal(e.target.value)}
          onKeyDown={(e) => { if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') e.currentTarget.form?.requestSubmit() }} />
        <div className="ask-controls">
          <label>Budget (USD)
            <input type="number" min="0.0001" step="0.0001" required value={budget} onChange={(e) => setBudget(e.target.value)} />
          </label>
          <label>Step limit
            <input type="number" min="1" step="1" required value={steps} onChange={(e) => setSteps(e.target.value)} />
          </label>
          <button className="button primary" disabled={busy}>{busy ? 'Starting' : 'Start research'}</button>
        </div>
        <p className="note">
          The budget covers model calls, not search fees, and is an estimate-based limit. A small budget
          may use the cheaper model or stop early. Every model call, search and page read counts as a step.
        </p>
        {error && <p className="note error" role="alert">{error}</p>}
      </form>
      <section className="examples">
        <h2>Or start from an example</h2>
        <ul>
          {EXAMPLES.map((text) => (
            <li key={text}><button type="button" onClick={() => { setGoal(text); document.getElementById('goal')?.focus() }}>{text}</button></li>
          ))}
        </ul>
      </section>
    </div>
  )
}
