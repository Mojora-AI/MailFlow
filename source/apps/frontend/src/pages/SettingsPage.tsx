import { useQuery } from '@tanstack/react-query'

import { api } from '@/api/client'
import type { Page, Tenant, TenantSetting } from '@/api/types'
import { useAuth } from '@/auth/context'
import { IconBuilding, IconSettings } from '@/components/icons'
import {
  EmptyState,
  ErrorBanner,
  LoadingRow,
  PageShell,
  Panel,
  StatusBadge,
  TableSkeleton,
} from '@/components/ui'
import { formatDateTime } from '@/lib/format'
import { statusLabel } from '@/lib/labels'

export function SettingsPage(): JSX.Element {
  const { can, activeTenant } = useAuth()

  const tenant = useQuery({
    queryKey: ['tenant', 'current', activeTenant?.tenant_id],
    queryFn: () => api.get<Tenant>('/tenants/current'),
  })

  const settings = useQuery({
    queryKey: ['settings', activeTenant?.tenant_id],
    queryFn: () => api.get<Page<TenantSetting>>('/settings?page_size=200'),
  })

  return (
    <PageShell
      title="Einstellungen"
      description="Konfiguration des aktiven Unternehmens."
    >
      <ErrorBanner error={tenant.error ?? settings.error} />

      <Panel title="Unternehmen" icon={<IconBuilding size={18} />}>
        {tenant.isPending ? <LoadingRow /> : null}
        {tenant.data ? (
          <dl className="definition-list">
            <dt>Name</dt>
            <dd>{tenant.data.name}</dd>
            <dt>Kennung</dt>
            <dd className="mono">{tenant.data.slug}</dd>
            <dt>Status</dt>
            <dd>
              <StatusBadge
                status={tenant.data.status}
                label={statusLabel(tenant.data.status)}
              />
            </dd>
            <dt>Sprache</dt>
            <dd>{tenant.data.default_locale}</dd>
            <dt>Zeitzone</dt>
            <dd>{tenant.data.default_timezone}</dd>
            <dt>Angelegt</dt>
            <dd>{formatDateTime(tenant.data.created_at)}</dd>
          </dl>
        ) : null}
        {!can('tenant:manage') ? (
          <p className="small muted" style={{ marginTop: '1.1rem' }}>
            Ihre Rolle erlaubt keine Änderungen an den Unternehmensdaten.
          </p>
        ) : null}
      </Panel>

      <Panel title="Konfigurationswerte" icon={<IconSettings size={18} />}>
        {settings.isPending ? <TableSkeleton rows={3} /> : null}
        {settings.data ? (
          settings.data.items.length === 0 ? (
            <EmptyState
              title="Keine Konfigurationswerte hinterlegt"
              detail="Konfigurationswerte werden angelegt, sobald Funktionen sie benötigen."
            />
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Schlüssel</th>
                    <th>Wert</th>
                    <th>Beschreibung</th>
                    <th>Zuletzt geändert</th>
                  </tr>
                </thead>
                <tbody>
                  {settings.data.items.map((setting) => (
                    <tr key={setting.id}>
                      {/* Monospace for the two technical columns only - a key
                          and a JSON value are read character by character. */}
                      <td className="mono cell-primary">{setting.key}</td>
                      <td className="mono small">{JSON.stringify(setting.value)}</td>
                      <td className="small">{setting.description ?? '—'}</td>
                      <td className="small faint cell-numeric">
                        {formatDateTime(setting.updated_at)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )
        ) : null}
        {can('settings:manage') ? (
          <p className="small muted" style={{ marginTop: '1.1rem' }}>
            Änderungen an Konfigurationswerten sind derzeit über die API möglich; eine
            Bearbeitungsoberfläche folgt, sobald die Werte fachlich wirksam werden.
          </p>
        ) : (
          <p className="small muted" style={{ marginTop: '1.1rem' }}>
            Ihre Rolle erlaubt nur das Lesen dieser Werte.
          </p>
        )}
      </Panel>
    </PageShell>
  )
}
