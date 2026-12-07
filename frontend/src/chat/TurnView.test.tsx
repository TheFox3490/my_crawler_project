import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'

import type { SourceRef } from '@/api/types'

import { startTurn } from './turn'
import { TurnView } from './TurnView'

const original = 'https://example.com/postmortems/incident'
const pointId = 'c0d95da0-cdd0-4bfc-94e3-9db5c78e38b1'

function renderTurn(source: SourceRef) {
  const turn = {
    ...startTurn('Что произошло?'),
    status: 'done' as const,
    answer: '[Постмортем](http://www.example.com/postmortems/incident/#cause) и [другая ссылка](https://other.example/)',
    artifact: {
      artifact_id: 'art_example',
      thread_id: 'thread_example',
      created_at_utc: '',
      question: 'Что произошло?',
      sources: [source],
      usage: null,
    },
  }
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={['/c/thread_example']}><TurnView turn={turn} /></MemoryRouter>,
  )
}

describe('links to sources', () => {
  it('uses the same local route for an inline citation and its card', () => {
    const markup = renderTurn({ title: 'Отчёт', company: null, url: original, point_id: pointId })
    expect(markup.split(`href="/sources/${pointId}"`)).toHaveLength(3)
    expect(markup).toContain('href="https://other.example/"')
  })

  it('keeps the original links when no local document is known', () => {
    const markup = renderTurn({ title: 'Отчёт', company: null, url: original })
    expect(markup).not.toContain('href="/sources/')
    expect(markup).toContain(`href="${original}"`)
    expect(markup).toContain('href="http://www.example.com/postmortems/incident/#cause"')
  })
})
