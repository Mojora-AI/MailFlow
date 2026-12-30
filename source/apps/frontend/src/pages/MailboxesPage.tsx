import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from '@/api/client'
import type {
  Mailbox,
  MailboxSyncStatus,
  MicrosoftMailboxCandidate,
  MicrosoftStatus,
  Page,
  SyncRun,
} from '@/api/types'
import { useAuth } from '@/auth/context'
import { IconInbox, IconRefresh } from '@/components/icons'
import { ConnectionBadge, MailboxProviderMark } from '@/components/MailboxIdentity'
import {
  EmptyState,
  ErrorBanner,
  KpiBadge,
  LoadingRow,
  PageShell,
  Panel,
  StatusBadge,
  TableSkeleton,
} from '@/components/ui'
import { formatDateTime } from '@/lib/format'
import { backendMessage, formatNumber, statusLabel } from '@/lib/labels'
import { connectionFor } from '@/lib/mailProvider'

function SyncSummary({ run }: { run: SyncRun | null }): JSX.Element {
  if (!run) return <span className="faint small">Noch kein Import</span>
  return (
    <span className="stack" style={{ gap: '0.25rem' }}>
      <StatusBadge status={run.status} label={statusLabel(run.status)} />
      {run.status === 'failed' ? (
        <span className="cell-sub">
          {backendMessage(run.safe_error_summary ?? '') || run.error_code}
        </span>
      ) : (
        <span className="cell-sub cell-numeric">
          {formatNumber(run.created_count)} neu · {formatNumber(run.updated_count)} aktualisiert
          {run.removed_count > 0 ? ` · ${formatNumber(run.removed_count)} entfernt` : ''}
          {run.throttled_count > 0 ? ` · ${formatNumber(run.throttled_count)}× gedrosselt` : ''}
        </span>
      )}
    </span>
  )
}

function MailboxRow({ mailbox }: { mailbox: Mailbox }): JSX.Element {
  const { can } = useAuth()
  const queryClient = useQueryClient()
  const [error, setError] = useState<unknown>(null)

  const syncStatus = useQuery({
    queryKey: ['mailbox-sync-status', mailbox.id],
    queryFn: () => api.get<MailboxSyncStatus>(`/mailboxes/${mailbox.id}/sync-status`),
    enabled: can('sync:read'),
  })

  const toggle = useMutation({
    mutationFn: (enabled: boolean) =>
      api.patch<Mailbox>(`/mailboxes/${mailbox.id}`, { processing_enabled: enabled }),
    onSuccess: async () => {
      setError(null)
      await queryClient.invalidateQueries({ queryKey: ['mailboxes'] })
    },
    onError: (caught) => setError(caught),
  })

  const startSync = useMutation({
    mutationFn: () => api.post<SyncRun>(`/mailboxes/${mailbox.id}/sync`, {}),
    onSuccess: async () => {
      setError(null)
      await queryClient.invalidateQueries({ queryKey: ['mailbox-sync-status', mailbox.id] })
      await queryClient.invalidateQueries({ queryKey: ['mailboxes'] })
      await queryClient.invalidateQueries({ queryKey: ['messages'] })
    },
    onError: (caught) => setError(caught),
  })

  const running = syncStatus.data?.running ?? false
  const { hint } = connectionFor(mailbox.status)

  return (
    <tr data-testid={`mailbox-${mailbox.address}`}>
      <td className="cell-primary">
        {/* Same provider mark and connection badge the dashboard uses - a
            mailbox must not look connected in one place and merely "active"
            in another. */}
        <span className="mailbox-cell">
          <MailboxProviderMark mailbox={mailbox} />
          <span className="mailbox-cell-text">
            <span>{mailbox.address}</span>
            {mailbox.display_name ? (
              <span className="cell-sub">{mailbox.display_name}</span>
            ) : null}
          </span>
        </span>
        {error ? <ErrorBanner error={error} /> : null}
      </td>
      <td>{statusLabel(mailbox.mailbox_type)}</td>
      <td>
        <ConnectionBadge status={mailbox.status} />
        {hint ? <span className="cell-sub">{hint}</span> : null}
        {mailbox.last_error_code ? (
          <span className="cell-sub mono" data-testid="mailbox-error">
            {mailbox.last_error_code}
          </span>
        ) : null}
      </td>
      <td>
        {can('mailbox:manage') ? (
          <label className="row" style={{ marginBottom: 0, gap: '0.45rem' }}>
            <input
              type="checkbox"
              aria-label={`Verarbeitung für ${mailbox.address}`}
              checked={mailbox.processing_enabled}
              disabled={toggle.isPending}
              onChange={(event) => toggle.mutate(event.target.checked)}
            />
            <span className="small">{mailbox.processing_enabled ? 'Aktiv' : 'Inaktiv'}</span>
          </label>
        ) : (
          <span className="small">
            {mailbox.processing_enabled ? 'Aktiv' : 'Inaktiv'}
          </span>
        )}
      </td>
      <td>Posteingang</td>
      <td className="cell-numeric">{formatDateTime(mailbox.last_successful_sync_at)}</td>
      <td>
        <SyncSummary run={syncStatus.data?.latest_run ?? null} />
      </td>
      <td>
        {can('sync:trigger') ? (
          <button
            type="button"
            className="primary small"
            data-testid={`sync-${mailbox.address}`}
            disabled={!mailbox.processing_enabled || startSync.isPending || running}
            onClick={() => startSync.mutate()}
          >
            <IconRefresh size={14} />
            {startSync.isPending || running ? 'Import läuft …' : 'Import starten'}
          </button>
        ) : null}
      </td>
    </tr>
  )
}

export function MailboxesPage(): JSX.Element {
  const { can, activeTenant } = useAuth()
  const queryClient = useQueryClient()
  const [formError, setFormError] = useState<unknown>(null)

  const connection = useQuery({
    queryKey: ['microsoft-status', activeTenant?.tenant_id],
    queryFn: () => api.get<MicrosoftStatus>('/integrations/microsoft/status'),
  })

  const mailboxes = useQuery({
    queryKey: ['mailboxes', activeTenant?.tenant_id],
    queryFn: () => api.get<Page<Mailbox>>('/mailboxes?page_size=100'),
  })

  const connected = connection.data?.status === 'connected'

  const candidates = useQuery({
    queryKey: ['microsoft-mailbox-candidates', activeTenant?.tenant_id],
    queryFn: () =>
      api.get<MicrosoftMailboxCandidate[]>('/integrations/microsoft/mailboxes'),
    enabled: connected && can('mailbox:manage'),
  })

  const register = useMutation({
    mutationFn: (candidate: MicrosoftMailboxCandidate) =>
      api.post<Mailbox>('/mailboxes', {
        address: candidate.address,
        display_name: candidate.display_name,
        microsoft_mailbox_id: candidate.microsoft_mailbox_id,
        processing_enabled: false,
      }),
    onSuccess: async () => {
      setFormError(null)
      await queryClient.invalidateQueries({ queryKey: ['mailboxes'] })
      await queryClient.invalidateQueries({ queryKey: ['microsoft-mailbox-candidates'] })
    },
    onError: (error) => setFormError(error),
  })

  return (
    <PageShell
      title="Postfächer"
      description="Postfächer, die MailFlow lesen darf. Ein neues Postfach ist zunächst inaktiv."
      actions={
        mailboxes.data ? (
          <KpiBadge
            value={mailboxes.data.total}
            label="Postfächer"
            singular="Postfach"
            icon={<IconInbox size={22} />}
          />
        ) : null
      }
    >
      <ErrorBanner error={mailboxes.error ?? formError} />

      {!connected ? (
        <div className="alert alert-info" role="status" data-testid="no-connection">
          Microsoft 365 ist noch nicht verbunden. Stellen Sie zuerst unter
          „Integrationen“ eine Verbindung her.
        </div>
      ) : null}

      {connected && can('mailbox:manage') ? (
        <Panel
          title="Verfügbare Postfächer"
          icon={<IconInbox size={18} />}
          form
          note={
            'Mit delegierten Berechtigungen ist das Postfach des zustimmenden Kontos '
            + 'erreichbar. Weitere Postfächer würden zusätzliche Berechtigungen erfordern, '
            + 'die MailFlow bewusst nicht anfordert.'
          }
        >
          {candidates.isPending ? <LoadingRow /> : null}
          <ErrorBanner error={candidates.error} />
          <div className="stack">
            {(candidates.data ?? []).map((candidate) => (
              <div key={candidate.microsoft_mailbox_id} className="spread">
                <span className="text-strong">{candidate.address}</span>
                {candidate.already_configured ? (
                  <span className="badge badge-neutral">Bereits konfiguriert</span>
                ) : (
                  <button
                    type="button"
                    className="small"
                    disabled={register.isPending}
                    onClick={() => register.mutate(candidate)}
                  >
                    Hinzufügen
                  </button>
                )}
              </div>
            ))}
          </div>
        </Panel>
      ) : null}

      {mailboxes.isPending ? <TableSkeleton rows={3} /> : null}

      {mailboxes.data ? (
        mailboxes.data.items.length === 0 ? (
          <EmptyState
            title="Noch kein Postfach konfiguriert"
            detail="Nach dem Verbinden von Microsoft 365 kann ein Postfach hinzugefügt werden."
          />
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Adresse</th>
                  <th>Typ</th>
                  <th>Status</th>
                  <th>Verarbeitung</th>
                  <th>Ordner</th>
                  <th>Letzter Import</th>
                  <th>Letzter Lauf</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {mailboxes.data.items.map((mailbox) => (
                  <MailboxRow key={mailbox.id} mailbox={mailbox} />
                ))}
              </tbody>
            </table>
          </div>
        )
      ) : null}
    </PageShell>
  )
}
