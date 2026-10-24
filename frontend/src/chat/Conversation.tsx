import { useQueryClient } from '@tanstack/react-query'
import { ArrowUp, Info, Loader2 } from 'lucide-react'
import { useEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'

import { useThreadMessages } from '@/api/queries'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'

import { sendMessage, useLiveState } from './liveTurns'
import { turnsFromHistory } from './turn'
import { TurnView } from './TurnView'

const EXAMPLES = [
  'Были ли инциденты, когда истёкший TLS-сертификат положил прод?',
  'Как у Cloudflare регулярное выражение вызвало глобальный outage?',
  'Найди случаи, когда неудачная миграция БД привела к простою',
  'Что известно про сбои из-за ошибок в конфигурации BGP?',
]

function Composer({ disabled, onSend }: { disabled: boolean; onSend: (text: string) => void }) {
  const [text, setText] = useState('')
  const submit = (e?: FormEvent) => {
    e?.preventDefault()
    const message = text.trim()
    if (!message || disabled) return
    onSend(message)
    setText('')
  }
  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) submit(e)
  }
  return (
    <form onSubmit={submit} className="relative">
      <Textarea
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={onKeyDown}
        placeholder="Опишите инцидент или задайте вопрос о постмортемах…"
        rows={2}
        className="max-h-48 min-h-[3.25rem] resize-none bg-background pr-12 text-base md:text-sm"
        autoFocus
      />
      <Button
        type="submit"
        size="icon"
        disabled={disabled || !text.trim()}
        className="absolute right-2 bottom-2 rounded-full"
        aria-label="Отправить"
      >
        {disabled ? <Loader2 className="animate-spin" /> : <ArrowUp />}
      </Button>
    </form>
  )
}

/** A conversation; `onFirstMessage` is set for a new one (it has nothing saved yet, so nothing is loaded). */
export function Conversation({ threadId, onFirstMessage }: { threadId: string; onFirstMessage?: () => void }) {
  const queryClient = useQueryClient()
  const messages = useThreadMessages(threadId, !onFirstMessage)
  const live = useLiveState(threadId)
  const history = useMemo(() => turnsFromHistory(messages.data ?? []), [messages.data])
  // the live turn until the saved conversation has it (a conversation loaded mid-turn already holds the question)
  const liveTurn =
    live.turn && (live.turn.status === 'streaming' || history.length <= live.baseTurns) ? live.turn : null
  const turns = liveTurn ? [...history.slice(0, live.baseTurns), liveTurn] : history
  const streaming = liveTurn?.status === 'streaming'

  const bottom = useRef<HTMLDivElement>(null)
  const stick = useRef(true) // follow the stream unless the user scrolled up
  useEffect(() => {
    if (stick.current) bottom.current?.scrollIntoView({ block: 'end' })
  })

  const send = (text: string) => {
    onFirstMessage?.()
    stick.current = true
    void sendMessage(queryClient, threadId, text, history.length)
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div
        className="min-h-0 flex-1 overflow-y-auto"
        onScroll={(e) => {
          const el = e.currentTarget
          stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
        }}
      >
        <div className="mx-auto w-full max-w-3xl space-y-10 px-4 py-6">
          {messages.isLoading && <Loader2 className="mx-auto size-5 animate-spin text-muted-foreground" />}
          {messages.isError && <p className="text-center text-sm text-destructive">Не удалось загрузить разговор</p>}
          {!messages.isLoading && turns.length === 0 && (
            <div className="space-y-6 pt-[12vh] text-center">
              <div className="space-y-2">
                <h1 className="text-2xl font-semibold">Поиск по постмортемам</h1>
                <p className="text-muted-foreground">
                  Агент ищет похожие инциденты в базе публичных постмортемов SRE/DevOps и отвечает со ссылками на
                  источники.
                </p>
              </div>
              <div className="grid gap-2 text-left sm:grid-cols-2">
                {EXAMPLES.map((q) => (
                  <button
                    key={q}
                    onClick={() => send(q)}
                    className="rounded-lg border p-3 text-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                  >
                    {q}
                  </button>
                ))}
              </div>
            </div>
          )}
          {turns.map((turn, i) => (
            <TurnView key={i} turn={turn} />
          ))}
          {live.notice && !streaming && (
            <div className="flex items-start gap-2 text-sm text-muted-foreground">
              <Info className="mt-0.5 size-4 shrink-0" />
              <span className="break-words">Последний ответ завершился ошибкой: {live.notice}</span>
            </div>
          )}
          <div ref={bottom} />
        </div>
      </div>
      <div className="mx-auto w-full max-w-3xl px-4 pb-4">
        <Composer disabled={streaming} onSend={send} />
        <p className="mt-1.5 text-center text-xs text-muted-foreground">
          Ответ строится по найденным документам; проверяйте выводы по ссылкам.
        </p>
      </div>
    </div>
  )
}
