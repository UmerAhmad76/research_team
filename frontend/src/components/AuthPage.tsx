import { useState, type FormEvent } from 'react'
import { Mark } from '../App'
import { api, setToken } from '../lib/api'

const TEAM = [
  ['planner', 'Planner', 'splits your question into tasks'],
  ['researcher', 'Researchers', 'search the web and read pages, several at once'],
  ['writer', 'Writer', 'drafts a report with numbered sources'],
  ['critic', 'Critic', 'scores the draft and sends it back if it falls short, up to 3 versions'],
]

export default function AuthPage() {
  const [mode, setMode] = useState<'login' | 'register'>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const registering = mode === 'register'

  async function submit(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      if (registering) {
        if (new TextEncoder().encode(password).length > 72) throw new Error('Use a shorter password (72 bytes at most).')
        await api.register(email, password)
        setMode('login') // if sign-in fails now, the account already exists
      }
      setToken((await api.login(email, password)).access_token)
    } catch (caught) {
      setError((caught as Error).message)
      setBusy(false)
    }
  }

  return (
    <div className="auth">
      <section className="auth-intro">
        <p className="brand"><Mark />Research Team</p>
        <h1>Ask one question. Watch four agents answer it.</h1>
        <ol className="relay-intro">
          {TEAM.map(([key, name, job], index) => (
            <li key={key} className={`agent-${key}`} style={{ marginInlineStart: `calc(${index} * var(--step))` }}>
              <strong>{name}</strong> {job}.
            </li>
          ))}
        </ol>
      </section>
      <section className="auth-panel">
        <form onSubmit={submit}>
          <h2>{registering ? 'Create your account' : 'Sign in'}</h2>
          <label>Email
            <input type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
          </label>
          <label>Password
            <input type="password" required minLength={registering ? 8 : 1} value={password}
              autoComplete={registering ? 'new-password' : 'current-password'}
              onChange={(e) => setPassword(e.target.value)} />
            {registering && <small>At least 8 characters.</small>}
          </label>
          {error && <p className="note error" role="alert">{error}</p>}
          <button className="button primary" disabled={busy}>
            {busy ? 'Please wait' : registering ? 'Create account' : 'Sign in'}
          </button>
          <p className="note">
            {registering ? 'Already have an account? ' : 'New here? '}
            <button type="button" className="link" onClick={() => { setMode(registering ? 'login' : 'register'); setError('') }}>
              {registering ? 'Sign in' : 'Create an account'}
            </button>
          </p>
        </form>
      </section>
    </div>
  )
}
