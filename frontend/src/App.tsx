import { Loader2 } from 'lucide-react'
import { Navigate, Route, Routes } from 'react-router'

import { useMe } from '@/api/queries'
import { Button } from '@/components/ui/button'
import { ChatLayout } from '@/layout/ChatLayout'
import { LoginPage } from '@/layout/LoginPage'
import { SourcePage } from '@/sources/SourcePage'

export function App() {
  const me = useMe()

  if (me.isPending) {
    return (
      <div className="flex min-h-dvh items-center justify-center">
        <Loader2 className="size-6 animate-spin text-muted-foreground" />
      </div>
    )
  }
  if (me.isError) {
    return (
      <div className="flex min-h-dvh flex-col items-center justify-center gap-3 p-4 text-center">
        <p>Сервис недоступен</p>
        <Button variant="outline" onClick={() => me.refetch()}>
          Повторить
        </Button>
      </div>
    )
  }
  if (!me.data) return <LoginPage />

  return (
    <Routes>
      <Route path="/" element={<ChatLayout me={me.data} />} />
      <Route path="/c/:threadId" element={<ChatLayout me={me.data} />} />
      <Route path="/sources/:pointId" element={<SourcePage />} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  )
}
