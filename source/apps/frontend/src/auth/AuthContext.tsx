/**
 * Session state.
 *
 * The provider owns the access token (in memory, via the api client), the
 * current user and the active tenant. It also owns the "silent restore" on page
 * load: because the refresh token is an HttpOnly cookie, a reload can recover a
 * session without the user retyping a password, and without anything credential
 * shaped ever being readable by scripts.
 */

import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'

import { api, setAccessToken, setSessionLostHandler } from '@/api/client'
import type { CurrentUser, LoginResponse, Permission, TenantOption, TokenResponse } from '@/api/types'
import { errorMessage } from '@/lib/labels'
import { restoreSession } from './session'
import { AuthContext, type AuthContextValue, type SessionState } from './context'

export function AuthProvider({ children }: { children: ReactNode }): JSX.Element {
  const [state, setState] = useState<SessionState>('loading')
  const [user, setUser] = useState<CurrentUser | null>(null)
  const [tenants, setTenants] = useState<TenantOption[]>([])
  const [sessionEndedReason, setSessionEndedReason] = useState<string | null>(null)

  const applyUser = useCallback((loaded: CurrentUser) => {
    setUser(loaded)
    setTenants(loaded.tenants)
    setState(loaded.active_tenant ? 'authenticated' : 'needs_tenant')
  }, [])

  const clearSession = useCallback((reason: string | null) => {
    setAccessToken(null)
    setUser(null)
    setTenants([])
    setSessionEndedReason(reason)
    setState('anonymous')
  }, [])

  const refreshUser = useCallback(async () => {
    const loaded = await api.get<CurrentUser>('/auth/me')
    applyUser(loaded)
  }, [applyUser])

  // Silent restore: ask the backend to mint a new access token from the cookie.
  //
  // There is deliberately **no** `useRef` guard here. An earlier version had one,
  // and it caused the bug this comment exists to prevent: under StrictMode React
  // mounts, cleans up, and mounts again. The ref made the second run bail out,
  // while the first run's cleanup had already flipped its `cancelled` flag - so
  // the (successful) response was discarded and the provider stayed in `loading`
  // forever. The network log looked perfect; the UI hung.
  //
  // Instead the effect is allowed to run as often as React likes, and
  // `restoreSession()` de-duplicates the actual round trip. `active` only guards
  // against setting state after *this* run was torn down, which is the one thing
  // it should do.
  useEffect(() => {
    let active = true

    void restoreSession().then((loaded) => {
      if (!active) return
      if (loaded) {
        applyUser(loaded)
      } else {
        // No usable cookie - a perfectly normal first visit, not an expiry.
        setAccessToken(null)
        setState('anonymous')
      }
    })

    return () => {
      active = false
    }
  }, [applyUser])

  // A 401 that survives a refresh attempt ends the session everywhere at once.
  useEffect(() => {
    setSessionLostHandler(() => {
      // Same wording as the `session_expired` envelope, from one source.
      clearSession(errorMessage('session_expired'))
    })
    return () => setSessionLostHandler(null)
  }, [clearSession])

  const login = useCallback(
    async (email: string, password: string) => {
      const response = await api.post<LoginResponse>('/auth/login', { email, password })
      setAccessToken(response.access_token)
      setSessionEndedReason(null)
      setTenants(response.tenants)
      const loaded = await api.get<CurrentUser>('/auth/me')
      applyUser(loaded)
    },
    [applyUser],
  )

  const logout = useCallback(async () => {
    try {
      await api.post('/auth/logout')
    } finally {
      clearSession(null)
    }
  }, [clearSession])

  const selectTenant = useCallback(
    async (tenantId: string) => {
      const token = await api.put<TokenResponse>('/auth/active-tenant', { tenant_id: tenantId })
      setAccessToken(token.access_token)
      await refreshUser()
    },
    [refreshUser],
  )

  const can = useCallback(
    (permission: Permission) => user?.active_tenant?.permissions.includes(permission) ?? false,
    [user],
  )

  const value = useMemo<AuthContextValue>(
    () => ({
      state,
      user,
      tenants,
      activeTenant: user?.active_tenant ?? null,
      sessionEndedReason,
      login,
      logout,
      selectTenant,
      can,
      refreshUser,
    }),
    [state, user, tenants, sessionEndedReason, login, logout, selectTenant, can, refreshUser],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
