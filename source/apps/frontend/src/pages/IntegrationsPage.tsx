import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'

import { api } from '@/api/client'
import type { MicrosoftStatus, StartConnectionResponse } from '@/api/types'
import { useAuth } from '@/auth/context'
import { IconCheck, IconPlug, IconRefresh } from '@/components/icons'
import {
  ErrorBanner,
  LoadingRow,
  PageShell,
  Panel,
  StatusBadge,
} from '@/components/ui'
import { formatDateTime } from '@/lib/format'
import { backendMessage, connectionStatusLabel, scopePurpose } from '@/lib/labels'

/** Messages for the `?microsoft=…` marker the OAuth callback appends. */
const CALLBACK_TEXT: Record<string, string> = {
  connected: 'Das fiktive Demo-Postfach ist verbunden. Es wurde kein Microsoft-Konto kontaktiert.',
  error: 'Die Verbindung wurde nicht hergestellt.',
  not_configured: 'Der Demo-Adapter ist auf dieser Installation deaktiviert.',
}

export function IntegrationsPage(): JSX.Element {
  const { can, activeTenant } = useAuth()
  const queryClient = useQueryClient()
  const [searchParams, setSearchParams] = useSearchParams()
  const [actionError, setActionError] = useState<unknown>(null)

  const callbackResult = searchParams.get('microsoft')
  const callbackCode = searchParams.get('code')

  const query = useQuery({
    queryKey: ['microsoft-status', activeTenant?.tenant_id],
    queryFn: () => api.get<MicrosoftStatus>('/integrations/microsoft/status'),
  })

  // Clear the callback marker once it has been shown, so a reload does not
  // repeat a stale message.
  useEffect(() => {
    if (!callbackResult) return
    const timer = setTimeout(() => setSearchParams({}, { replace: true }), 8000)
    return () => clearTimeout(timer)
  }, [callbackResult, setSearchParams])

  const connect = useMutation({
    mutationFn: () => api.post<StartConnectionResponse>('/integrations/microsoft/connect', {}),
    onSuccess: (response) => {
      setActionError(null)
      // The URL is built by the backend from configuration, never from input.
      window.location.assign(response.authorization_url)
    },
    onError: (error) => setActionError(error),
  })

  const validate = useMutation({
    mutationFn: () => api.post<MicrosoftStatus>('/integrations/microsoft/validate'),
    onSuccess: async () => {
      setActionError(null)
      await queryClient.invalidateQueries({ queryKey: ['microsoft-status'] })
    },
    onError: (error) => setActionError(error),
  })

  const disconnect = useMutation({
    mutationFn: () => api.post<MicrosoftStatus>('/integrations/microsoft/disconnect'),
    onSuccess: async () => {
      setActionError(null)
      await queryClient.invalidateQueries({ queryKey: ['microsoft-status'] })
      await queryClient.invalidateQueries({ queryKey: ['mailboxes'] })
    },
    onError: (error) => setActionError(error),
  })

  const status = query.data
  const busy = connect.isPending || validate.isPending || disconnect.isPending
  const actions = status?.available_actions ?? []
  const manageable = can('integration:manage')

  return (
    <PageShell
      title="Integrationen"
      description="Externe Systeme, die MailFlow anbinden kann"
      actions={
        status ? (
          <StatusBadge
            status={status.status}
            label={connectionStatusLabel(status.status)}
          />
        ) : null
      }
    >
      {callbackResult ? (
        <div
          className={callbackResult === 'connected' ? 'alert alert-ok' : 'alert alert-error'}
          role="status"
          data-testid="callback-result"
        >
          {CALLBACK_TEXT[callbackResult] ?? 'Unbekanntes Ergebnis.'}
          {callbackCode ? <span className="small mono"> ({callbackCode})</span> : null}
        </div>
      ) : null}

      <ErrorBanner error={query.error ?? actionError} />
      {query.isPending ? <LoadingRow /> : null}

      {status ? (
        <>
          {/* Microsoft is identified by name, not by its brand colours: this is a
              Mojora surface that happens to talk to Microsoft, not a Microsoft
              admin centre. */}
          <Panel
            title="Microsoft Graph (lokale Simulation)"
            icon={<IconPlug size={20} />}
            className="card-accent"
            form
            actions={
              <>
                <StatusBadge
                  status={status.status}
                  label={connectionStatusLabel(status.status)}
                />
                {status.configured ? null : (
                  <span className="badge badge-neutral">Nicht konfiguriert</span>
                )}
              </>
            }
          >
            <p className="panel-note">
              Fiktive Postfächer lokal simulieren. MailFlow greift{' '}
              <strong>ausschließlich lesend</strong> zu. Es werden keine E-Mails
              gesendet, beantwortet, verschoben, gelöscht oder als gelesen markiert.
            </p>

            <dl className="definition-list">
              <dt>Verbindungsstatus</dt>
              <dd data-testid="ms-status">
                <StatusBadge
                  status={status.status}
                  label={connectionStatusLabel(status.status)}
                />
              </dd>
              <dt>Betriebsart</dt>
              <dd className="mono">{status.mode}</dd>
              <dt>Microsoft-Organisation</dt>
              <dd className="mono">
                {status.microsoft_tenant_name ?? status.microsoft_tenant_id ?? '—'}
              </dd>
              <dt>Verbunden durch</dt>
              <dd>{status.microsoft_account ?? '—'}</dd>
              <dt>Verbunden seit</dt>
              <dd>{formatDateTime(status.connected_at)}</dd>
              <dt>Zuletzt geprüft</dt>
              <dd>{formatDateTime(status.last_validated_at)}</dd>
              <dt>Erteilte Berechtigungen</dt>
              <dd>
                {status.granted_scopes.length > 0 ? (
                  <span className="row" style={{ gap: '0.3rem' }}>
                    {status.granted_scopes.map((scope) => (
                      <span key={scope} className="badge badge-neutral mono">
                        {scope}
                      </span>
                    ))}
                  </span>
                ) : (
                  '—'
                )}
              </dd>
              {status.error_code ? (
                <>
                  <dt>Fehlercode</dt>
                  <dd className="mono" data-testid="ms-error-code">
                    {status.error_code}
                  </dd>
                </>
              ) : null}
            </dl>

            <div className="alert alert-info" role="status" style={{ marginTop: '1.1rem' }}>
              {backendMessage(status.message)}
            </div>

            <div className="row">
              {!status.configured ? (
                <button type="button" className="primary" disabled data-testid="connect-button">
                  <IconPlug size={15} />
                  Demo-Postfach verbinden (deaktiviert)
                </button>
              ) : null}

              {actions.includes('connect') || actions.includes('reconnect') ? (
                <button
                  type="button"
                  className="primary"
                  data-testid="connect-button"
                  disabled={!manageable || busy}
                  onClick={() => connect.mutate()}
                >
                  <IconPlug size={15} />
                  {actions.includes('reconnect')
                    ? 'Erneut anmelden'
                    : 'Fiktives Demo-Postfach verbinden'}
                </button>
              ) : null}

              {actions.includes('validate') ? (
                <button
                  type="button"
                  data-testid="validate-button"
                  disabled={!manageable || busy}
                  onClick={() => validate.mutate()}
                >
                  <IconRefresh size={15} />
                  Verbindung prüfen
                </button>
              ) : null}

              {actions.includes('disconnect') ? (
                <button
                  type="button"
                  className="danger"
                  data-testid="disconnect-button"
                  disabled={!manageable || busy}
                  onClick={() => disconnect.mutate()}
                >
                  Verbindung trennen
                </button>
              ) : null}
            </div>

            {!manageable ? (
              <p className="small faint" style={{ marginTop: '0.85rem' }}>
                Nur die Administration des Unternehmens darf die Verbindung verwalten.
              </p>
            ) : null}
          </Panel>

          <Panel
            title="Angeforderte Berechtigungen"
            icon={<IconCheck size={18} />}
            note="Es werden keine Berechtigungen zum Senden, Ändern, Verschieben oder Löschen angefordert."
          >
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Berechtigung</th>
                    <th>Zweck</th>
                    <th>Schreibzugriff</th>
                  </tr>
                </thead>
                <tbody>
                  {status.required_scopes.map((scope) => (
                    <tr key={scope.scope}>
                      <td className="cell-primary mono">{scope.scope}</td>
                      <td>{scopePurpose(scope.scope, scope.purpose)}</td>
                      <td>
                        {scope.write_access ? (
                          <span className="badge badge-danger">Ja</span>
                        ) : (
                          <span className="badge badge-ok">Nein</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>
        </>
      ) : null}
    </PageShell>
  )
}
