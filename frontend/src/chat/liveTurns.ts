// Turns in progress, per conversation. They live outside the components, so a turn keeps streaming while the
// user opens another conversation, and a new conversation keeps its turn when the URL changes to /c/<id>.

import type { QueryClient } from '@tanstack/react-query'
import { useSyncExternalStore } from 'react'

import { ApiError, streamChat } from '@/api/client'
import type { Me } from '@/api/types'

import { applyEvent, startTurn, type Turn } from './turn'

export interface LiveState {
  /** The turn being streamed, or one that failed before the server saved it (rejected with 429, network error). */
  turn: Turn | null
  /** Why the last turn failed after the server had saved it; the saved conversation shows the turn itself. */
  notice: string | null
  /** Turns the saved conversation had when the live turn started: once it has more, the live turn is shown from there. */
  baseTurns: number
}

const EMPTY: LiveState = { turn: null, notice: null, baseTurns: 0 }
const states = new Map<string, LiveState>()
const listeners = new Set<() => void>()

function set(threadId: string, update: (s: LiveState) => LiveState) {
  states.set(threadId, update(states.get(threadId) ?? EMPTY))
  listeners.forEach((l) => l())
}

function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function useLiveState(threadId: string): LiveState {
  return useSyncExternalStore(subscribe, () => states.get(threadId) ?? EMPTY)
}

export function isStreaming(threadId: string): boolean {
  return states.get(threadId)?.turn?.status === 'streaming'
}

export function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 429 && error.limits) return `Дневной лимит исчерпан: ${error.message}`
    if (error.status === 404) return 'Разговор не найден'
    return error.message
  }
  return error instanceof Error ? `Соединение прервано: ${error.message}` : String(error)
}

/** Sends a question and streams the agent's turn into the store; resolves when the turn is over. */
export async function sendMessage(
  queryClient: QueryClient,
  threadId: string,
  message: string,
  baseTurns: number,
): Promise<void> {
  if (isStreaming(threadId)) return
  set(threadId, () => ({ turn: startTurn(message), notice: null, baseTurns }))
  let started = false
  let failure: string | null = null
  try {
    await streamChat(message, threadId, (event) => {
      if (event.type === 'start') started = true
      if (event.type === 'error') failure = event.message
      if (event.type === 'done' && event.limits) {
        const limits = event.limits
        queryClient.setQueryData<Me>(['me'], (me) => (me ? { ...me, limits } : me))
      }
      set(threadId, (s) => ({ ...s, turn: s.turn && applyEvent(s.turn, event) }))
    })
    if (!failure && states.get(threadId)?.turn?.status === 'streaming') failure = 'ответ оборвался'
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      // the session expired: back to the login form
      set(threadId, () => EMPTY)
      queryClient.setQueryData(['me'], null)
      return
    }
    failure = errorText(error)
  }

  void queryClient.invalidateQueries({ queryKey: ['me'] })
  if (!started) {
    // the server never took the turn: it is not in the saved conversation, so it stays here with its error
    set(threadId, (s) => ({ ...s, turn: s.turn && { ...s.turn, status: 'error', error: failure } }))
    return
  }
  // the saved conversation now holds the turn: show it from there once it is loaded (also when the user has
  // opened another conversation meanwhile, hence refetchType 'all')
  await Promise.all([
    queryClient.invalidateQueries({ queryKey: ['messages', threadId], refetchType: 'all' }),
    queryClient.invalidateQueries({ queryKey: ['threads'] }),
  ])
  set(threadId, (s) => ({ ...s, turn: null, notice: failure }))
}
