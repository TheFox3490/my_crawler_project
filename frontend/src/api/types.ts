// Shapes of the agent API (agents/incident_agent/flask_app.py, streaming.py, artifacts.py).

export interface Limits {
  spent_rub_today: number
  limit_rub: number
  questions_today: number
  limit_questions: number
}

export interface Me {
  user: string
  limits: Limits
}

export interface ThreadSummary {
  thread_id: string
  updated_at_utc: string
  turns: number
  first_question: string
}

export interface SourceRef {
  point_id?: string | null
  title: string | null
  company: string | null
  url: string | null
}

export interface SourceDocument {
  title: string | null
  company: string | null
  date: string | null
  url: string | null
  markdown: string | null
}

export interface ArtifactPreview {
  artifact_id: string
  thread_id: string
  created_at_utc: string
  question: string
  sources: SourceRef[]
  usage: Usage | null
}

export interface Usage {
  input_tokens: number
  output_tokens: number
  model_rub: number
  search_rub: number
  total_rub: number
}

export interface ToolTraceItem {
  tool_call_id: string
  name: string
  input: Record<string, unknown>
  status: 'done' | 'pending'
  summary: string | null
  result_preview: string
}

export type ThreadMessage =
  | { id: string; role: 'user'; content: string }
  | { id: string; role: 'assistant'; content: string; tools: ToolTraceItem[]; artifact: ArtifactPreview | null }

/** Events of POST /api/chat/stream (Server-Sent Events, one JSON object per `data:` line). */
export type StreamEvent =
  | { type: 'start'; thread_id: string }
  | { type: 'reasoning'; text: string }
  | { type: 'token'; text: string }
  | { type: 'tool_start'; id: string; name: string; input: Record<string, unknown> }
  | { type: 'tool_end'; id: string; name: string; summary: string }
  | { type: 'retry'; reason: string }
  | { type: 'done'; answer: string; artifact: ArtifactPreview | null; usage: Usage | null; limits?: Limits }
  | { type: 'error'; message: string }
