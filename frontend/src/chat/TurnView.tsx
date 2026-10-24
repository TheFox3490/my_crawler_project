import { AlertCircle, ExternalLink } from 'lucide-react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

import type { SourceRef, Usage } from '@/api/types'

import { Steps } from './Steps'
import type { Turn } from './turn'

function Answer({ text, streaming }: { text: string; streaming: boolean }) {
  return (
    <div className="prose prose-sm max-w-none break-words dark:prose-invert prose-a:break-all prose-pre:whitespace-pre-wrap">
      <Markdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ href, children }) => (
            <a href={href} target="_blank" rel="noopener noreferrer">
              {children}
            </a>
          ),
        }}
      >
        {text}
      </Markdown>
      {streaming && <span className="inline-block h-4 w-1.5 animate-pulse bg-foreground/60 align-text-bottom" />}
    </div>
  )
}

function hostOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, '')
  } catch {
    return url
  }
}

function Sources({ sources }: { sources: SourceRef[] }) {
  const items = sources.filter((s) => s.url)
  if (!items.length) return null
  return (
    <div className="space-y-1.5">
      <div className="text-xs font-medium tracking-wide text-muted-foreground uppercase">Источники</div>
      <div className="grid gap-2 sm:grid-cols-2">
        {items.map((s) => (
          <a
            key={s.url}
            href={s.url!}
            target="_blank"
            rel="noopener noreferrer"
            className="group flex min-w-0 flex-col gap-0.5 rounded-lg border bg-card p-3 text-sm transition-colors hover:bg-muted"
          >
            <span className="line-clamp-2 font-medium group-hover:underline">{s.title || s.url}</span>
            <span className="flex items-center gap-1 truncate text-xs text-muted-foreground">
              {s.company && <span className="truncate">{s.company} ·</span>}
              <span className="truncate">{hostOf(s.url!)}</span>
              <ExternalLink className="size-3 shrink-0" />
            </span>
          </a>
        ))}
      </div>
    </div>
  )
}

function UsageLine({ usage }: { usage: Usage }) {
  const tokens = usage.input_tokens + usage.output_tokens
  return (
    <div className="text-xs text-muted-foreground">
      {usage.total_rub.toFixed(2)} ₽ · {Math.round(tokens / 1000)}k токенов
    </div>
  )
}

export function TurnView({ turn }: { turn: Turn }) {
  const streaming = turn.status === 'streaming'
  return (
    <div className="space-y-4">
      <div className="flex justify-end">
        <div className="max-w-[85%] rounded-2xl bg-muted px-4 py-2.5 whitespace-pre-wrap break-words">{turn.question}</div>
      </div>
      <div className="space-y-4">
        <Steps steps={turn.steps} streaming={streaming} answering={!!turn.answer} />
        {(turn.answer || (streaming && turn.steps.length === 0)) && (
          <Answer text={turn.answer} streaming={streaming} />
        )}
        {turn.status === 'error' && (
          <div className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">
            <AlertCircle className="mt-0.5 size-4 shrink-0" />
            <span className="break-words">{turn.error || 'Ответ не был получен'}</span>
          </div>
        )}
        {turn.artifact && <Sources sources={turn.artifact.sources} />}
        {turn.usage && <UsageLine usage={turn.usage} />}
      </div>
    </div>
  )
}
