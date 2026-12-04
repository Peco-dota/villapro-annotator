import { useQuery } from '@tanstack/react-query'
import { getMe } from './api'

const TOKEN_KEY = 'visionq_token'
const USER_KEY = 'visionq_user'

export interface AuthUser {
  username: string
  role: string                // 'admin' | 'user' (legacy: 'customer')
  permissions?: string[]
}

export type Perm = 'data' | 'train' | 'detection_view' | 'detection_control' | 'detection_manage' | 'recordings' | 'files'

export function can(user: AuthUser | null | undefined, perm: Perm): boolean {
  return user?.role === 'admin' || !!user?.permissions?.includes(perm)
}

/** Current user, refreshed from the server (permissions can change while logged in). */
export function useMe(): AuthUser | null {
  const { data } = useQuery<AuthUser>({ queryKey: ['me'], queryFn: getMe, staleTime: 30_000 })
  return data ?? getUser()
}

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY)
}

export function setToken(token: string) {
  localStorage.setItem(TOKEN_KEY, token)
}

export function clearToken() {
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem(USER_KEY)
}

export function isLoggedIn(): boolean {
  return !!getToken()
}

export function getUser(): AuthUser | null {
  const raw = localStorage.getItem(USER_KEY)
  if (!raw) return null
  try { return JSON.parse(raw) } catch { return null }
}

export function setUser(user: AuthUser) {
  localStorage.setItem(USER_KEY, JSON.stringify(user))
}
