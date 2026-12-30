import { useState } from 'react'
import { Navigate } from 'react-router-dom'

import { useAuth } from '@/auth/context'
import { BrandMark } from '@/components/Brand'
import { PRODUCT_NAME } from '@/lib/branding'
import { ErrorBanner } from '@/components/ui'
import { roleLabel } from '@/lib/labels'

export function TenantSelectPage(): JSX.Element {
  const { state, tenants, selectTenant } = useAuth()
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState<string | null>(null)

  if (state === 'anonymous') return <Navigate to="/login" replace />
  if (state === 'authenticated') return <Navigate to="/" replace />

  async function choose(tenantId: string): Promise<void> {
    setError(null)
    setBusy(tenantId)
    try {
      await selectTenant(tenantId)
    } catch (caught) {
      setError(caught)
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="centered-page">
      <div className="centered-card">
        <div className="login-brand">
          <BrandMark size={54} />
          <div>
            <h1 className="login-title">Unternehmen auswählen</h1>
            <p className="login-tagline">{PRODUCT_NAME}</p>
          </div>
        </div>

        <p className="small muted" style={{ textAlign: 'center' }}>
          Ihr Konto ist mehreren Unternehmen zugeordnet. Alle Daten und Berechtigungen
          gelten ausschließlich für das gewählte Unternehmen.
        </p>

        <ErrorBanner error={error} />

        {tenants.length === 0 ? (
          <p className="muted small">
            Ihrem Konto ist derzeit kein aktives Unternehmen zugeordnet.
          </p>
        ) : (
          <div className="stack" style={{ marginTop: '1rem' }}>
            {tenants.map((tenant) => (
              <button
                key={tenant.tenant_id}
                type="button"
                style={{ width: '100%', justifyContent: 'space-between', minHeight: 52 }}
                disabled={busy !== null}
                onClick={() => void choose(tenant.tenant_id)}
              >
                <span className="stack" style={{ gap: 0, alignItems: 'flex-start' }}>
                  <strong>{tenant.name}</strong>
                  <span className="small faint">{roleLabel(tenant.role)}</span>
                </span>
                {tenant.via_platform_elevation ? (
                  <span className="badge badge-warn">Plattform-Zugriff</span>
                ) : null}
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
