import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, ApiError } from './client'
import type { Me } from './types'

/** The signed-in user, or null when signed out (the API answers 401). */
export function useMe() {
  return useQuery({
    queryKey: ['me'],
    queryFn: async (): Promise<Me | null> => {
      try {
        return await api.me()
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) return null
        throw error
      }
    },
    staleTime: 60_000,
  })
}

export function useThreads(enabled: boolean) {
  return useQuery({ queryKey: ['threads'], queryFn: api.threads, enabled })
}

/** A saved conversation; a conversation that has no saved turn yet is empty (the API answers 404). */
export function useThreadMessages(threadId: string, enabled = true) {
  return useQuery({
    queryKey: ['messages', threadId],
    enabled,
    queryFn: async () => {
      try {
        return await api.messages(threadId)
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) return []
        throw error
      }
    },
    staleTime: Infinity, // a conversation only changes through this client's own turns, which refetch it
  })
}

export function useLogin() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ username, password }: { username: string; password: string }) => api.login(username, password),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['me'] }),
  })
}

export function useLogout() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: api.logout,
    onSuccess: () => {
      queryClient.clear()
      queryClient.setQueryData(['me'], null)
    },
  })
}
