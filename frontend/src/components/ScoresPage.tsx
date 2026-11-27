import { useCallback, useEffect, useState } from 'react'
import { api } from '../lib/api'
import { trimNumber } from '../lib/format'

// The columns come from the database's eval_summary view, so they are shown as returned.
const label = (key: string) => key.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase())
const show = (value: unknown) => (value === null || value === undefined ? 'None' : typeof value === 'object' ? JSON.stringify(value) : trimNumber(String(value)))

export default function ScoresPage() {
  const [rows, setRows] = useState<Record<string, unknown>[] | null>(null)
  const [error, setError] = useState('')
  const load = useCallback(() => {
    setError('')
    api.evals().then((data) => setRows(data.summary)).catch((e: Error) => setError(e.message))
  }, [])
  useEffect(load, [load])

  return (
    <div className="page">
      <h1>Scores</h1>
      <p className="lead">Task completion and cost across your runs. Report quality is the critic's score on each run.</p>
      {error && <p className="banner danger" role="alert">{error} <button className="link" onClick={load}>Try again</button></p>}
      {!error && rows === null && <p className="note">Loading scores</p>}
      {rows?.length === 0 && <p className="empty">No scores yet. They appear after your first run ends. <a href="#/new">Start research</a></p>}
      {rows?.map((row, index) => (
        <dl className="score-grid" key={index}>
          {Object.entries(row).filter(([key]) => key !== 'user_id').map(([key, value]) => (
            <div key={key}><dt>{label(key)}</dt><dd>{show(value)}</dd></div>
          ))}
        </dl>
      ))}
    </div>
  )
}
