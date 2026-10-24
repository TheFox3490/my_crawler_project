import { Brain, ChevronRight, FileText, Lightbulb, Loader2, MessageSquareText, RotateCcw, Search } from 'lucide-react'
import { useState } from 'react'

import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { cn } from '@/lib/utils'

import type { Step, ToolStep } from './turn'

function toolLabel(step: ToolStep): { icon: typeof Search; title: string } {
  const input = step.input
  if (step.name === 'search_incidents') {
    const company = typeof input.company === 'string' && input.company ? ` · ${input.company}` : ''
    return { icon: Search, title: `Поиск: «${String(input.query ?? '')}»${company}` }
  }
  if (step.name === 'read_incident') return { icon: FileText, title: 'Чтение инцидента' }
  if (step.name === 'research_update') {
    return { icon: Lightbulb, title: `Гипотеза: ${String(input.hypothesis ?? '')}` }
  }
  return { icon: FileText, title: step.name }
}

function StepRow({ step }: { step: Step }) {
  if (step.kind === 'tool') {
    const { icon: Icon, title } = toolLabel(step)
    return (
      <li className="flex gap-2">
        {step.status === 'running' ? (
          <Loader2 className="mt-0.5 size-4 shrink-0 animate-spin text-muted-foreground" />
        ) : (
          <Icon className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        )}
        <div className="min-w-0">
          <div className="break-words">{title}</div>
          {step.summary && <div className="break-words text-xs text-muted-foreground">{step.summary}</div>}
        </div>
      </li>
    )
  }
  if (step.kind === 'retry') {
    return (
      <li className="flex gap-2 text-amber-700 dark:text-amber-400">
        <RotateCcw className="mt-0.5 size-4 shrink-0" />
        <span>Ответ отправлен на доработку: в нём была ссылка, которой нет в результатах поиска</span>
      </li>
    )
  }
  const Icon = step.kind === 'reasoning' ? Brain : MessageSquareText
  return (
    <li className="flex gap-2 text-muted-foreground">
      <Icon className="mt-0.5 size-4 shrink-0" />
      <p className="min-w-0 whitespace-pre-wrap break-words text-xs leading-relaxed">{step.text.trim()}</p>
    </li>
  )
}

function counts(steps: Step[]): string {
  const searches = steps.filter((s) => s.kind === 'tool' && s.name === 'search_incidents').length
  const reads = steps.filter((s) => s.kind === 'tool' && s.name === 'read_incident').length
  const parts = []
  if (searches) parts.push(`поисков: ${searches}`)
  if (reads) parts.push(`прочитано: ${reads}`)
  return parts.join(', ')
}

/** The agent's work before the answer; open while the agent works, folded once the answer is being written. */
export function Steps({ steps, streaming, answering }: { steps: Step[]; streaming: boolean; answering: boolean }) {
  const [open, setOpen] = useState<boolean | null>(null) // null: follow the stream
  if (!steps.length && !streaming) return null
  const isOpen = open ?? (streaming && !answering)
  const current = steps.at(-1)
  const summary = counts(steps)

  return (
    <Collapsible open={isOpen} onOpenChange={setOpen}>
      <CollapsibleTrigger className="flex w-full items-center gap-1.5 text-left text-sm text-muted-foreground hover:text-foreground">
        <ChevronRight className={cn('size-4 shrink-0 transition-transform', isOpen && 'rotate-90')} />
        {streaming ? (
          <span className="flex items-center gap-1.5">
            <Loader2 className="size-3.5 animate-spin" />
            {current?.kind === 'reasoning' ? 'Думает…' : current?.kind === 'tool' ? 'Ищет…' : 'Работает…'}
            {summary && <span className="text-xs">({summary})</span>}
          </span>
        ) : (
          <span>Ход работы{summary && ` · ${summary}`}</span>
        )}
      </CollapsibleTrigger>
      <CollapsibleContent>
        <ol className="mt-2 ml-2 space-y-2 border-l pl-4 text-sm">
          {steps.map((step, i) => (
            <StepRow key={step.kind === 'tool' ? step.id : `${step.kind}-${i}`} step={step} />
          ))}
        </ol>
      </CollapsibleContent>
    </Collapsible>
  )
}
