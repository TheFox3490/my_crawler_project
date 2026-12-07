import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter, Route, Routes } from 'react-router'
import { expect, it } from 'vitest'

import type { SourceDocument } from '@/api/types'

import { SourcePage } from './SourcePage'

it('renders the stored text without images and links back to the chat and original', () => {
  const queryClient = new QueryClient()
  const pointId = 'c0d95da0-cdd0-4bfc-94e3-9db5c78e38b1'
  const original = 'https://example.com/postmortem'
  queryClient.setQueryData<SourceDocument>(['source', pointId], {
    title: 'Отчёт',
    company: 'Example',
    date: '2022-06-21',
    url: original,
    markdown: '## Причина сбоя\n\nТекст **постмортема**.\n\n![График](https://images.example.com/chart.png)',
  })

  const markup = renderToStaticMarkup(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[{ pathname: `/sources/${pointId}`, state: { from: '/c/old-thread' } }]}>
        <Routes><Route path="/sources/:pointId" element={<SourcePage />} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )

  expect(markup).toContain('<h2>Причина сбоя</h2>')
  expect(markup).toContain('<strong>постмортема</strong>')
  expect(markup).toContain(`href="${original}"`)
  expect(markup).toContain('href="/c/old-thread"')
  expect(markup).not.toContain('images.example.com')
})
