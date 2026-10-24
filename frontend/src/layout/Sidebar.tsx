import { LogOut, MessageSquarePlus } from 'lucide-react'
import { NavLink } from 'react-router'

import { useLogout, useThreads } from '@/api/queries'
import type { Limits, Me } from '@/api/types'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'

function when(iso: string): string {
  const date = new Date(iso)
  const today = new Date()
  if (date.toDateString() === today.toDateString()) {
    return date.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' })
  }
  return date.toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' })
}

function Meter({ label, value, limit, format }: { label: string; value: number; limit: number; format: (n: number) => string }) {
  const share = Math.min(1, limit ? value / limit : 0)
  return (
    <div className="space-y-1">
      <div className="flex justify-between text-xs text-muted-foreground">
        <span>{label}</span>
        <span>
          {format(value)} / {format(limit)}
        </span>
      </div>
      <div className="h-1.5 overflow-hidden rounded-full bg-muted">
        <div
          className={cn('h-full rounded-full', share >= 1 ? 'bg-destructive' : share > 0.8 ? 'bg-amber-500' : 'bg-primary/70')}
          style={{ width: `${share * 100}%` }}
        />
      </div>
    </div>
  )
}

function LimitsPanel({ limits }: { limits: Limits }) {
  return (
    <div className="space-y-2">
      <div className="text-xs font-medium text-muted-foreground">Лимиты на сегодня</div>
      <Meter label="Вопросы" value={limits.questions_today} limit={limits.limit_questions} format={String} />
      <Meter label="Расход" value={limits.spent_rub_today} limit={limits.limit_rub} format={(n) => `${n.toFixed(n < 10 ? 2 : 0)} ₽`} />
    </div>
  )
}

export function Sidebar({ me, onNewChat, onNavigate }: { me: Me; onNewChat: () => void; onNavigate: () => void }) {
  const threads = useThreads(true)
  const logout = useLogout()

  return (
    <div className="flex h-full flex-col gap-3 p-3">
      <Button variant="outline" className="justify-start" onClick={onNewChat}>
        <MessageSquarePlus />
        Новый разговор
      </Button>
      <nav className="-mx-1 min-h-0 flex-1 overflow-y-auto px-1">
        {threads.data?.length === 0 && <p className="px-2 py-1 text-sm text-muted-foreground">Разговоров пока нет</p>}
        <ul className="space-y-0.5">
          {threads.data?.map((t) => (
            <li key={t.thread_id}>
              <NavLink
                to={`/c/${t.thread_id}`}
                onClick={onNavigate}
                className={({ isActive }) =>
                  cn(
                    'block rounded-md px-2 py-1.5 text-sm transition-colors hover:bg-sidebar-accent',
                    isActive && 'bg-sidebar-accent font-medium',
                  )
                }
              >
                <span className="line-clamp-2 break-words">{t.first_question}</span>
                <span className="text-xs font-normal text-muted-foreground">
                  {when(t.updated_at_utc)}
                  {t.turns > 1 && ` · ответов: ${t.turns}`}
                </span>
              </NavLink>
            </li>
          ))}
        </ul>
      </nav>
      <div className="space-y-3 border-t pt-3">
        <LimitsPanel limits={me.limits} />
        <div className="flex items-center justify-between gap-2">
          <span className="truncate text-sm">{me.user}</span>
          <Button variant="ghost" size="sm" onClick={() => logout.mutate()} disabled={logout.isPending}>
            <LogOut />
            Выйти
          </Button>
        </div>
      </div>
    </div>
  )
}
