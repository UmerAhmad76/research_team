import { useCallback, useEffect, useState } from 'react'
import AuthPage from './components/AuthPage'
import NewRun from './components/NewRun'
import RunPage from './components/RunPage'
import ScoresPage from './components/ScoresPage'
import { api, getToken, setToken } from './lib/api'
import { statusLabel, when } from './lib/format'
import { isActive, type Run } from './lib/types'

const PAGE = 30

function useHashRoute() {
  const [hash, setHash] = useState(window.location.hash)
  useEffect(() => {
    const update = () => setHash(window.location.hash)
    window.addEventListener('hashchange', update)
    return () => window.removeEventListener('hashchange', update)
  }, [])
  return hash.replace(/^#/, '') || '/new'
}

export default function App() {
  const [token, setLocalToken] = useState(getToken)
  useEffect(() => {
    const update = () => setLocalToken(getToken())
    window.addEventListener('auth-change', update)
    return () => window.removeEventListener('auth-change', update)
  }, [])
  // The key resets all signed-in state when the account changes.
  return token ? <Workspace key={token} /> : <AuthPage />
}

function Workspace() {
  const route = useHashRoute()
  const [runs, setRuns] = useState<Run[] | null>(null)
  const [limit, setLimit] = useState(PAGE)
  const [listError, setListError] = useState('')
  const [menuOpen, setMenuOpen] = useState(false)

  const refresh = useCallback(async () => {
    try {
      setRuns((await api.listRuns(0, limit)).items)
      setListError('')
    } catch (error) {
      setListError((error as Error).message)
    }
  }, [limit])

  useEffect(() => { void refresh() }, [refresh])
  useEffect(() => { setMenuOpen(false); window.scrollTo(0, 0) }, [route])
  const anyActive = runs?.some((run) => isActive(run.status))
  useEffect(() => {
    if (!anyActive) return
    const timer = setInterval(() => void refresh(), 5000)
    return () => clearInterval(timer)
  }, [anyActive, refresh])

  const runId = route.match(/^\/runs\/([^/]+)$/)?.[1]

  return (
    <div className="shell">
      <header className="rail">
        <div className="rail-top">
          <a className="brand" href="#/new"><Mark />Research Team</a>
          <button className="menu-button" aria-expanded={menuOpen} aria-controls="rail-body"
            onClick={() => setMenuOpen(!menuOpen)}>{menuOpen ? 'Close' : 'Menu'}</button>
        </div>
        <div id="rail-body" className={menuOpen ? 'rail-body open' : 'rail-body'}>
          <a className="button primary" href="#/new">New research</a>
          <nav aria-label="Your runs" className="history">
            <h2>Your runs</h2>
            {listError && <p className="note error" role="alert">{listError} <button className="link" onClick={() => void refresh()}>Try again</button></p>}
            {runs?.length === 0 && <p className="note">Nothing yet. Your runs will appear here.</p>}
            {runs === null && !listError && <p className="note">Loading your runs</p>}
            <ul>
              {runs?.map((run) => (
                <li key={run.id}>
                  <a href={`#/runs/${run.id}`} aria-current={run.id === runId ? 'page' : undefined}>
                    <span className="history-goal">{run.goal}</span>
                    <span className="history-meta">
                      <span className={`dot ${run.status}`} aria-hidden="true" />
                      {statusLabel[run.status]}, {when(run.created_at)}
                    </span>
                  </a>
                </li>
              ))}
            </ul>
            {runs && runs.length >= limit && limit < 100 &&
              <button className="link" onClick={() => setLimit(Math.min(limit + PAGE, 100))}>Show older runs</button>}
          </nav>
          <div className="rail-foot">
            <a href="#/scores" aria-current={route === '/scores' ? 'page' : undefined}>Scores</a>
            <button className="link" onClick={() => setToken(null)}>Sign out</button>
          </div>
        </div>
      </header>
      <main>
        {runId ? <RunPage key={runId} runId={runId} onChange={refresh} />
          : route === '/scores' ? <ScoresPage />
          : <NewRun onCreated={refresh} />}
      </main>
    </div>
  )
}

export const Mark = () => (
  <svg width="22" height="22" viewBox="0 0 16 16" aria-hidden="true">
    <rect x="1" y="2" width="4" height="3" rx="1" fill="var(--planner)" />
    <rect x="5" y="6" width="4" height="3" rx="1" fill="var(--researcher)" />
    <rect x="9" y="10" width="4" height="3" rx="1" fill="var(--writer)" />
    <rect x="12" y="6" width="3" height="3" rx="1" fill="var(--critic)" />
  </svg>
)
