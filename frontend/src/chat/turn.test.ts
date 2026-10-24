import { describe, expect, it } from 'vitest'

import type { StreamEvent } from '@/api/types'

import { applyEvent, startTurn, turnsFromHistory } from './turn'

const run = (events: StreamEvent[]) => events.reduce(applyEvent, startTurn('q'))

describe('applyEvent', () => {
  it('merges reasoning pieces and keeps text before a tool call out of the answer', () => {
    const turn = run([
      { type: 'reasoning', text: 'think ' },
      { type: 'reasoning', text: 'more' },
      { type: 'token', text: 'Let me search.' },
      { type: 'tool_start', id: 't1', name: 'search_incidents', input: { query: 'tls' } },
      { type: 'tool_end', id: 't1', name: 'search_incidents', summary: '5 results' },
      { type: 'token', text: 'The ' },
      { type: 'token', text: 'answer' },
    ])
    expect(turn.steps).toEqual([
      { kind: 'reasoning', text: 'think more' },
      { kind: 'text', text: 'Let me search.' },
      { kind: 'tool', id: 't1', name: 'search_incidents', input: { query: 'tls' }, status: 'done', summary: '5 results' },
    ])
    expect(turn.answer).toBe('The answer')
    expect(turn.status).toBe('streaming')
  })

  it('drops the answer on a retry and takes the final one from done', () => {
    const turn = run([
      { type: 'token', text: 'bad http://x' },
      { type: 'retry', reason: 'r' },
      { type: 'token', text: 'good' },
      { type: 'done', answer: 'good.', artifact: null, usage: null },
    ])
    expect(turn.answer).toBe('good.')
    expect(turn.status).toBe('done')
    expect(turn.steps).toEqual([{ kind: 'retry', reason: 'r' }])
  })

  it('records an error', () => {
    const turn = run([{ type: 'error', message: 'boom' }])
    expect(turn).toMatchObject({ status: 'error', error: 'boom' })
  })
})

describe('turnsFromHistory', () => {
  it('pairs questions with replies; a question without a reply is a failed turn', () => {
    const turns = turnsFromHistory([
      { id: '1', role: 'user', content: 'a' },
      {
        id: '2',
        role: 'assistant',
        content: 'A',
        artifact: null,
        tools: [{ tool_call_id: 't', name: 'read_incident', input: {}, status: 'done', summary: 's', result_preview: '' }],
      },
      { id: '3', role: 'user', content: 'b' },
      { id: '4', role: 'assistant', content: '', artifact: null, tools: [] },
    ])
    expect(turns.map((t) => [t.question, t.status, t.answer, t.steps.length])).toEqual([
      ['a', 'done', 'A', 1],
      ['b', 'error', '', 0],
    ])
  })
})
