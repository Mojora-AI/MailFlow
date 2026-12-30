/**
 * Route guards.
 *
 * These control *navigation*, not authorization. The backend re-checks every
 * permission on every request; hiding a route only spares the user a 403.
 */

import { Navigate, useLocation } from 'react-router-dom'
import type { ReactNode } from 'react'

import { useAuth } from './context'
import type { Permission } from '@/api/types'
import { FullPageMessage } from '@/components/FullPageMessage'

export function ProtectedRoute({ children }: { children: ReactNode }): JSX.Element {
  const { state } = useAuth()
  const location = useLocation()

  if (state === 'loading') return <FullPageMessage title="Sitzung wird geprüft …" />
  if (state === 'anonymous') {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />
  }
  if (state === 'needs_tenant') return <Navigate to="/select-tenant" replace />
  return <>{children}</>
}

export function RequirePermission({
  permission,
  children,
}: {
  permission: Permission
  children: ReactNode
}): JSX.Element {
  const { can } = useAuth()
  if (!can(permission)) {
    return (
      <FullPageMessage
        title="Kein Zugriff"
        detail="Ihre Rolle erlaubt diesen Bereich nicht. Wenden Sie sich an eine Administratorin oder einen Administrator Ihres Unternehmens."
      />
    )
  }
  return <>{children}</>
}
