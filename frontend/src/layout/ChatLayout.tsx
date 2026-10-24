import { Menu, MessageSquarePlus } from 'lucide-react'
import { useState } from 'react'
import { useNavigate, useParams } from 'react-router'

import { newThreadId } from '@/api/client'
import type { Me } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Conversation } from '@/chat/Conversation'
import { cn } from '@/lib/utils'

import { Sidebar } from './Sidebar'

/** "/" is a new conversation with a draft id; its first question moves the URL to /c/<id>. */
export function ChatLayout({ me }: { me: Me }) {
  const { threadId } = useParams()
  const navigate = useNavigate()
  const [draftId, setDraftId] = useState(newThreadId)
  const [menuOpen, setMenuOpen] = useState(false)
  const id = threadId ?? draftId

  const newChat = () => {
    setDraftId(newThreadId())
    setMenuOpen(false)
    navigate('/')
  }

  return (
    <div className="flex h-dvh overflow-hidden">
      {/* the sidebar is a column on wide screens and a drawer on phones */}
      <div
        className={cn('fixed inset-0 z-30 bg-black/40 md:hidden', menuOpen ? 'block' : 'hidden')}
        onClick={() => setMenuOpen(false)}
      />
      <aside
        className={cn(
          'fixed inset-y-0 left-0 z-40 w-72 border-r bg-sidebar transition-transform md:static md:translate-x-0',
          menuOpen ? 'translate-x-0' : '-translate-x-full',
        )}
      >
        <Sidebar me={me} onNewChat={newChat} onNavigate={() => setMenuOpen(false)} />
      </aside>
      <main className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center justify-between border-b px-2 py-1.5 md:hidden">
          <Button variant="ghost" size="icon" onClick={() => setMenuOpen(true)} aria-label="Разговоры">
            <Menu />
          </Button>
          <span className="text-sm font-medium">Постмортемы</span>
          <Button variant="ghost" size="icon" onClick={newChat} aria-label="Новый разговор">
            <MessageSquarePlus />
          </Button>
        </header>
        <div className="min-h-0 flex-1">
          <Conversation
            key={id}
            threadId={id}
            onFirstMessage={threadId ? undefined : () => navigate(`/c/${id}`, { replace: true })}
          />
        </div>
      </main>
    </div>
  )
}
