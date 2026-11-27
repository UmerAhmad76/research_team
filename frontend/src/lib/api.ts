import type { Run, RunDetail, TraceEvent } from './types'

export const API_URL: string = (import.meta.env.VITE_API_URL || 'http://127.0.0.1:8000').replace(/\/$/, '')

// sessionStorage: the token is cleared when the tab closes. Any script running on this
// page could read it, which is why report content is never rendered as raw HTML.
const TOKEN_KEY = 'research-team-token'
let memoryToken: string | null = null

export const getToken = (): string | null => {
  try {
    return sessionStorage.getItem(TOKEN_KEY) ?? memoryToken
  } catch {
    return memoryToken
  }
}

export const setToken = (token: string | null) => {
  memoryToken = token
  try {
    if (token) sessionStorage.setItem(TOKEN_KEY, token)
    else sessionStorage.removeItem(TOKEN_KEY)
  } catch {
    /* storage blocked: the in-memory copy still works */
  }
  window.dispatchEvent(new Event('auth-change'))
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}

function describe(status: number, body: unknown): string {
  const detail = (body as { detail?: unknown } | null)?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail
      .map((item: { loc?: unknown[]; msg?: string }) => `${item.loc?.slice(1).join('.') || 'input'}: ${item.msg}`)
      .join('. ')
  }
  return `The server returned an error (${status}).`
}

export const unreachable = `Can't reach the server at ${API_URL}. Check that the backend is running and that its CORS_ORIGINS includes ${window.location.origin}.`

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = getToken()
  let response: Response
  try {
    response = await fetch(API_URL + path, {
      ...init,
      headers: {
        ...(init.body ? { 'Content-Type': 'application/json' } : {}),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
    })
  } catch (error) {
    if ((error as Error).name === 'AbortError') throw error
    throw new ApiError(0, unreachable)
  }
  const body = await response.json().catch(() => null)
  if (!response.ok) {
    // An expired token sends the user back to sign in. Login failures stay on the form.
    if (response.status === 401 && token && !path.startsWith('/auth/')) setToken(null)
    throw new ApiError(response.status, describe(response.status, body))
  }
  return body as T
}

const post = <T,>(path: string, data: unknown) =>
  request<T>(path, { method: 'POST', body: JSON.stringify(data) })

export const api = {
  register: (email: string, password: string) => post('/auth/register', { email, password }),
  login: (email: string, password: string) =>
    post<{ access_token: string }>('/auth/login', { email, password }),
  createRun: (goal: string, budget_usd?: string, max_steps?: number) =>
    post<Run>('/runs', { goal, budget_usd, max_steps }),
  listRuns: (offset = 0, limit = 30) =>
    request<{ items: Run[] }>(`/runs?limit=${limit}&offset=${offset}`),
  getRun: (id: string, signal?: AbortSignal) =>
    request<RunDetail>(`/runs/${encodeURIComponent(id)}`, { signal }),
  replay: (id: string, signal?: AbortSignal) =>
    request<{ events: TraceEvent[] }>(`/runs/${encodeURIComponent(id)}/replay`, { signal }),
  evals: () => request<{ summary: Record<string, unknown>[] }>('/evals'),
}
