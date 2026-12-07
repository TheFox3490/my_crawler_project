import { createParser } from 'eventsource-parser'

import type { Limits, Me, SourceDocument, StreamEvent, ThreadMessage, ThreadSummary } from './types'

/** A non-2xx answer of the API; `body` is its JSON (the API always answers errors with {"error": ...}). */
export class ApiError extends Error {
  readonly status: number
  readonly body: Record<string, unknown>

  constructor(status: number, body: Record<string, unknown>) {
    super(typeof body.error === 'string' ? body.error : `HTTP ${status}`)
    this.status = status
    this.body = body
  }

  /** Today's limits, sent with a 429 of a chat request. */
  get limits(): Limits | null {
    return 'limit_rub' in this.body ? (this.body as unknown as Limits) : null
  }
}

async function errorOf(response: Response): Promise<ApiError> {
  const body = await response.json().catch(() => ({}))
  return new ApiError(response.status, body && typeof body === 'object' ? body : {})
}

async function request<T>(path: string, init?: RequestInit & { json?: unknown }): Promise<T> {
  const { json, ...rest } = init ?? {}
  const response = await fetch(path, {
    ...rest,
    headers: json === undefined ? rest.headers : { 'Content-Type': 'application/json', ...rest.headers },
    body: json === undefined ? rest.body : JSON.stringify(json),
  })
  if (!response.ok) throw await errorOf(response)
  return response.json() as Promise<T>
}

export const api = {
  me: () => request<Me>('/api/me'),
  login: (username: string, password: string) =>
    request<{ user: string }>('/api/login', { method: 'POST', json: { username, password } }),
  logout: () => request<{ ok: true }>('/api/logout', { method: 'POST' }),
  threads: () => request<{ items: ThreadSummary[] }>('/api/threads').then((r) => r.items),
  messages: (threadId: string) =>
    request<{ items: ThreadMessage[] }>(`/api/threads/${encodeURIComponent(threadId)}/messages`).then((r) => r.items),
  source: (pointId: string) => request<SourceDocument>(`/api/sources/${encodeURIComponent(pointId)}`),
}

/**
 * One agent turn over POST /api/chat/stream. EventSource can only GET, so the response body is read with fetch
 * and split into events by eventsource-parser. Rejects with ApiError when the turn does not start (401, 404, 429).
 */
export async function streamChat(
  message: string,
  threadId: string,
  onEvent: (event: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch('/api/chat/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify({ message, thread_id: threadId }),
    signal,
  })
  if (!response.ok || !response.body) throw await errorOf(response)

  const parser = createParser({
    onEvent: (e) => {
      try {
        onEvent(JSON.parse(e.data) as StreamEvent)
      } catch {
        // a malformed event is skipped: the final "done" carries the whole answer anyway
      }
    },
  })
  // TextDecoder rather than TextDecoderStream, which Safari has only since 16.4
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    parser.feed(decoder.decode(value, { stream: true }))
  }
  parser.feed(decoder.decode())
}

/** A thread id the API accepts: up to 64 letters, digits, '-' or '_'. */
export function newThreadId(): string {
  return crypto.randomUUID().replaceAll('-', '')
}
