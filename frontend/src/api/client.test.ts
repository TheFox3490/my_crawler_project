import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError, streamChat } from './client'
import type { StreamEvent } from './types'

function sse(chunks: Uint8Array[], status = 200): Response {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      chunks.forEach((c) => controller.enqueue(c))
      controller.close()
    },
  })
  return new Response(body, { status, headers: { 'Content-Type': 'text/event-stream' } })
}

afterEach(() => vi.unstubAllGlobals())

describe('streamChat', () => {
  it('parses events split across chunks, also in the middle of a multi-byte character', async () => {
    const text =
      'data: {"type": "start", "thread_id": "t"}\n\n' +
      'data: {"type": "token", "text": "Привет"}\n\n' +
      'data: {"type": "done", "answer": "Привет", "artifact": null, "usage": null}\n\n'
    const bytes = new TextEncoder().encode(text)
    const cut = new TextEncoder().encode(text.slice(0, text.indexOf('ив'))).length + 1 // inside "и"
    vi.stubGlobal('fetch', vi.fn(async () => sse([bytes.slice(0, 10), bytes.slice(10, cut), bytes.slice(cut)])))

    const events: StreamEvent[] = []
    await streamChat('q', 't', (e) => events.push(e))
    expect(events.map((e) => e.type)).toEqual(['start', 'token', 'done'])
    expect(events[1]).toEqual({ type: 'token', text: 'Привет' })
  })

  it('rejects with the API error when the turn does not start', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ error: 'daily limit', limit_rub: 30 }, { status: 429 })))
    const error = await streamChat('q', 't', () => {}).catch((e) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect(error.status).toBe(429)
    expect(error.limits).not.toBeNull()
  })
})
