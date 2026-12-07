import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, ExternalLink } from 'lucide-react'
import Markdown from 'react-markdown'
import { Link, useLocation, useParams } from 'react-router'
import remarkGfm from 'remark-gfm'

import { api, ApiError } from '@/api/client'
import { Button } from '@/components/ui/button'

function webUrl(value?: string | null, base?: string): string | undefined {
  if (!value) return undefined
  try {
    const url = new URL(value, base)
    if (url.protocol === 'https:' || url.protocol === 'http:') return url.href
  } catch {
    return undefined
  }
}

export function SourcePage() {
  const { pointId = '' } = useParams()
  const { state } = useLocation()
  const source = useQuery({ queryKey: ['source', pointId], queryFn: () => api.source(pointId) })
  const document = source.data
  const original = webUrl(document?.url ?? state?.originalUrl)
  const backTo = typeof state?.from === 'string' && /^\/c\/[\w-]+$/.test(state.from) ? state.from : '/'
  const missing = source.error instanceof ApiError && source.error.status === 404

  return (
    <main className="mx-auto min-h-dvh max-w-3xl px-4 py-6 sm:px-8 sm:py-10">
      <header className="mb-8 flex flex-wrap items-center justify-between gap-3 border-b pb-4">
        <Button asChild variant="ghost">
          <Link to={backTo}><ArrowLeft /> К чату</Link>
        </Button>
        {original && (
          <Button asChild variant="outline">
            <a href={original} target="_blank" rel="noopener noreferrer">Открыть оригинал <ExternalLink /></a>
          </Button>
        )}
      </header>
      {source.isPending && <p role="status">Загружаем источник…</p>}
      {source.isError && (
        <div role="alert" className="space-y-3">
          <p>{missing ? 'Сохранённая копия источника недоступна.' : 'Не удалось загрузить источник.'}</p>
          {!missing && <Button variant="outline" onClick={() => void source.refetch()}>Повторить</Button>}
        </div>
      )}
      {document && (
        <article>
          <h1 className="mb-2 break-words text-2xl font-semibold sm:text-3xl">{document.title || 'Источник'}</h1>
          {(document.company || document.date) && (
            <p className="text-sm text-muted-foreground">{[document.company, document.date].filter(Boolean).join(' · ')}</p>
          )}
          {document.markdown?.trim() ? (
            <div className="prose prose-sm mt-6 max-w-none break-words dark:prose-invert prose-pre:whitespace-pre-wrap">
              <Markdown
                remarkPlugins={[remarkGfm]}
                disallowedElements={['img']}
                skipHtml
                components={{
                  a: ({ href, children }) => {
                    const target = webUrl(href, original)
                    return target
                      ? <a href={target} target="_blank" rel="noopener noreferrer">{children}</a>
                      : <>{children}</>
                  },
                }}
              >
                {document.markdown}
              </Markdown>
            </div>
          ) : <p className="mt-6">Сохранённый текст недоступен.</p>}
        </article>
      )}
    </main>
  )
}
