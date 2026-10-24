// The state of one agent turn, built from the stream events (live) or from a saved message (history).

import type { ArtifactPreview, StreamEvent, ThreadMessage, Usage } from '@/api/types'

export interface ToolStep {
  kind: 'tool'
  id: string
  name: string
  input: Record<string, unknown>
  status: 'running' | 'done'
  summary: string | null
}

/** What the agent did before the answer, in order: its reasoning, text it wrote between tool calls, tool calls. */
export type Step =
  | ToolStep
  | { kind: 'reasoning'; text: string }
  | { kind: 'text'; text: string }
  | { kind: 'retry'; reason: string }

export interface Turn {
  question: string
  status: 'streaming' | 'done' | 'error'
  steps: Step[]
  /** The answer text; while streaming, the text of the model's current reply. */
  answer: string
  artifact: ArtifactPreview | null
  usage: Usage | null
  error: string | null
}

export function startTurn(question: string): Turn {
  return { question, status: 'streaming', steps: [], answer: '', artifact: null, usage: null, error: null }
}

export function applyEvent(turn: Turn, event: StreamEvent): Turn {
  switch (event.type) {
    case 'reasoning': {
      const last = turn.steps.at(-1)
      if (last?.kind === 'reasoning') {
        return { ...turn, steps: [...turn.steps.slice(0, -1), { ...last, text: last.text + event.text }] }
      }
      return { ...turn, steps: [...turn.steps, { kind: 'reasoning', text: event.text }] }
    }
    case 'token':
      return { ...turn, answer: turn.answer + event.text }
    case 'tool_start': {
      // text the model wrote before calling a tool is not the answer: it moves into the steps
      const steps: Step[] = turn.answer.trim() ? [...turn.steps, { kind: 'text', text: turn.answer.trim() }] : [...turn.steps]
      steps.push({ kind: 'tool', id: event.id, name: event.name, input: event.input, status: 'running', summary: null })
      return { ...turn, steps, answer: '' }
    }
    case 'tool_end':
      return {
        ...turn,
        steps: turn.steps.map((s) =>
          s.kind === 'tool' && s.id === event.id ? { ...s, status: 'done', summary: event.summary } : s,
        ),
      }
    case 'retry':
      // the citation check sent the answer back to the model: the text shown so far is discarded
      return { ...turn, answer: '', steps: [...turn.steps, { kind: 'retry', reason: event.reason }] }
    case 'done':
      return {
        ...turn,
        status: 'done',
        answer: event.answer || turn.answer,
        artifact: event.artifact,
        usage: event.usage,
        steps: turn.steps.map((s) => (s.kind === 'tool' ? { ...s, status: 'done' } : s)),
      }
    case 'error':
      return { ...turn, status: 'error', error: event.message }
    default:
      return turn
  }
}

/** A saved turn of the conversation: the user's message and the assistant's reply after it. */
export function turnFromHistory(
  user: Extract<ThreadMessage, { role: 'user' }>,
  reply: Extract<ThreadMessage, { role: 'assistant' }> | undefined,
): Turn {
  return {
    question: user.content,
    status: reply?.content ? 'done' : 'error',
    steps: (reply?.tools ?? []).map((t) => ({
      kind: 'tool',
      id: t.tool_call_id,
      name: t.name,
      input: t.input,
      status: 'done',
      summary: t.summary,
    })),
    answer: reply?.content ?? '',
    artifact: reply?.artifact ?? null,
    usage: reply?.artifact?.usage ?? null,
    error: reply?.content ? null : 'Ответ не был получен',
  }
}

export function turnsFromHistory(messages: ThreadMessage[]): Turn[] {
  const turns: Turn[] = []
  for (let i = 0; i < messages.length; i++) {
    const m = messages[i]
    if (m.role !== 'user') continue
    const next = messages[i + 1]
    turns.push(turnFromHistory(m, next?.role === 'assistant' ? next : undefined))
  }
  return turns
}
