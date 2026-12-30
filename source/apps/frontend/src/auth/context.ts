/** The auth context object and its hook, kept apart from the provider component
 * so that the provider module exports components only (fast refresh). */

import { createContext, useContext } from 'react'

import type { CurrentUser, Permission, TenantOption } from '@/api/types'

export type SessionState = 'loading' | 'anonymous' | 'needs_tenant' | 'authenticated'

export interface AuthContextValue {
  state: SessionState
  user: CurrentUser | null
  tenants: TenantOption[]
  activeTenant: CurrentUser['active_tenant']
  /** Set when the session ended unexpectedly, so the login page can explain why. */
  sessionEndedReason: string | null
  login: (email: string, password: string) => Promise<void>
  logout: () => Promise<void>
  selectTenant: (tenantId: string) => Promise<void>
  can: (permission: Permission) => boolean
  refreshUser: () => Promise<void>
}

export const AuthContext = createContext<AuthContextValue | null>(null)

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext)
  if (!context) throw new Error('useAuth must be used inside <AuthProvider>')
  return context
}
