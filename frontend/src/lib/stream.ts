// EventSource cannot send an Authorization header, so SSE is read with fetch.
import { API_URL, api, getToken, setToken } from './api'
import { TERMINAL_EVENTS, isActive, type TraceEvent } from './types'

/** Split complete SSE messages off the buffer and return their data payloads. */
export function parseSSE(buffer: string): { data: string[]; rest: string } {
  const blocks = buffer.replace(/\r\n/g, '\n').split('\n\n')
  const rest = blocks.pop() ?? ''
  const data = blocks
    .map((block) =>
      block
        .split('\n')
        .filter((line) => line.startsWith('data:'))
        .map((line) => line.slice(5).trimStart())
        .join('\n'),
    )
    .filter(Boolean)
  return { data, rest }
}

export type Connection = 'connecting' | 'live' | 'reconnecting' | 'closed'

const wait = (ms: number, signal: AbortSignal) =>
  new Promise<void>((resolve) => {
    const timer = setTimeout(resolve, ms)
    signal.addEventListener('abort', () => { clearTimeout(timer); resolve() }, { once: true })
  })

/** Follow a run until its final event, resuming after dropped connections. */
export async function followRun(
  runId: string,
  onEvent: (event: TraceEvent) => void,
  onState: (state: Connection) => void,
  signal: AbortSignal,
) {
  let lastStep = 0
  let delay = 1000
  onState('connecting')
  while (!signal.aborted) {
    try {
      const response = await fetch(`${API_URL}/runs/${encodeURIComponent(runId)}/stream`, {
        signal,
        headers: {
          Authorization: `Bearer ${getToken() ?? ''}`,
          ...(lastStep ? { 'Last-Event-ID': String(lastStep) } : {}),
        },
      })
      if (response.status === 401) return setToken(null)
      if (response.status === 404) break
      if (!response.ok || !response.body) throw new Error(`stream ${response.status}`)
      onState('live')
      delay = 1000
      const reader = response.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''
      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        const parsed = parseSSE(buffer + decoder.decode(value, { stream: true }))
        buffer = parsed.rest
        for (const text of parsed.data) {
          const event = JSON.parse(text) as TraceEvent
          lastStep = event.step_index
          onEvent(event)
          if (TERMINAL_EVENTS.has(event.event_type)) {
            await reader.cancel()
            return onState('closed')
          }
        }
      }
      // The server closed without a final event. Stop only if the run has ended.
      if (!isActive((await api.getRun(runId, signal)).status)) break
    } catch {
      if (signal.aborted) return
    }
    onState('reconnecting')
    await wait(delay, signal)
    delay = Math.min(delay * 2, 15000)
  }
  if (!signal.aborted) onState('closed')
}
