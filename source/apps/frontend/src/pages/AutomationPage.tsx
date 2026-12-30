/**
 * Automation settings and background status.
 *
 * The one screen that decides how much MailFlow does on its own, so the mode
 * choice states in plain words what each option means, and switching to the
 * automatic mode needs a separate, explicit confirmation rather than a click on
 * a radio button.
 *
 * Every number here comes from a row the API returned. There is no estimate, no
 * projected saving, and no counter that keeps its last value when the request
 * failed.
 */

import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, buildQuery } from '@/api/client'
import type {
  AutomationMode,
  AutomationSettings,
  AutomationSettingsUpdate,
  AutomationStatus,
  CommandResponse,
  Page,
  ProcessingJob,
} from '@/api/types'
import { useAuth } from '@/auth/context'
import {
  IconAlert,
  IconCheck,
  IconClock,
  IconRefresh,
  IconSearch,
} from '@/components/icons'
import {
  EmptyState,
  ErrorBanner,
  LoadingRow,
  Notice,
  PageShell,
  StatusBadge,
} from '@/components/ui'
import { formatDateTime } from '@/lib/format'
import {
  automationModeDescription,
  automationModeLabel,
  jobStatusLabel,
  jobTypeLabel,
} from '@/lib/labels'

const MODES: AutomationMode[] = ['safe', 'assisted', 'automatic']

export function AutomationPage(): JSX.Element {
  const { can, activeTenant } = useAuth()
  const queryClient = useQueryClient()
  const mayManage = can('automation:manage')

  const [pendingMode, setPendingMode] = useState<AutomationMode | null>(null)
  const [interval, setIntervalMinutes] = useState<number | null>(null)
  const [flash, setFlash] = useState<string | null>(null)

  const settings = useQuery({
    queryKey: ['automation-settings', activeTenant?.tenant_id],
    queryFn: () => api.get<AutomationSettings>('/automation/settings'),
  })

  const status = useQuery({
    queryKey: ['automation-status', activeTenant?.tenant_id],
    queryFn: () => api.get<AutomationStatus>('/automation/status'),
  })

  const jobs = useQuery({
    queryKey: ['automation-jobs', activeTenant?.tenant_id],
    queryFn: () =>
      api.get<Page<ProcessingJob>>(`/automation/jobs${buildQuery({ page_size: 15 })}`),
  })

  // Keep the interval field in step with the server until the user edits it.
  useEffect(() => {
    if (settings.data && interval === null) {
      setIntervalMinutes(settings.data.sync_interval_minutes)
    }
  }, [settings.data, interval])

  function refresh(): void {
    void queryClient.invalidateQueries({ queryKey: ['automation-settings'] })
    void queryClient.invalidateQueries({ queryKey: ['automation-status'] })
    void queryClient.invalidateQueries({ queryKey: ['automation-jobs'] })
  }

  const save = useMutation({
    mutationFn: (payload: AutomationSettingsUpdate) =>
      api.patch<AutomationSettings>('/automation/settings', payload),
    onSuccess: () => {
      setPendingMode(null)
      setFlash('Einstellungen gespeichert.')
      refresh()
    },
  })

  const sync = useMutation({
    mutationFn: () => api.post<CommandResponse>('/automation/sync', {}),
    onSuccess: (result) => {
      setFlash(result.message)
      refresh()
    },
  })

  const backfill = useMutation({
    mutationFn: () => api.post<CommandResponse>('/automation/backfill', { confirmed: true }),
    onSuccess: (result) => {
      setFlash(result.message)
      refresh()
    },
  })

  const retry = useMutation({
    mutationFn: (jobId: string) => api.post<ProcessingJob>(`/automation/jobs/${jobId}/retry`),
    onSuccess: () => {
      setFlash('Job erneut eingeplant.')
      refresh()
    },
  })

  const busy = save.isPending || sync.isPending || backfill.isPending || retry.isPending
  const current = settings.data

  return (
    <PageShell
      title="Automatisierung"
      description="Wie viel MailFlow selbstständig erledigt"
      actions={
        status.data ? (
          <span className="row" style={{ gap: '0.5rem' }}>
            <span className="small faint">Hintergrunddienst</span>
            <StatusBadge
              status={status.data.worker_running ? 'active' : 'disabled'}
              label={status.data.worker_running ? 'Läuft' : 'Nicht aktiv'}
            />
          </span>
        ) : null
      }
    >
      <ErrorBanner
        error={
          settings.error ?? status.error ?? jobs.error ?? save.error ?? sync.error
          ?? backfill.error ?? retry.error
        }
      />
      {flash ? <Notice tone="ok">{flash}</Notice> : null}
      {settings.isPending ? <LoadingRow /> : null}

      {current ? (
        <>
          {/* ------------------------------------------------------ mode -- */}
          <section className="card">
            <div className="card-header">
              <div className="card-title">
                <h2 style={{ margin: 0 }}>Automatisierungsmodus</h2>
              </div>
              <StatusBadge
                status={current.mode}
                label={automationModeLabel(current.mode)}
              />
            </div>

            <div className="stack" role="radiogroup" aria-label="Automatisierungsmodus">
              {MODES.map((mode) => (
                <label
                  key={mode}
                  className={`mode-option${current.mode === mode ? ' is-active' : ''}`}
                >
                  <input
                    type="radio"
                    name="automation-mode"
                    value={mode}
                    checked={(pendingMode ?? current.mode) === mode}
                    disabled={!mayManage || busy}
                    onChange={() => {
                      setFlash(null)
                      if (mode === 'automatic') {
                        // Never applied straight away - the confirmation below
                        // has to be answered first.
                        setPendingMode('automatic')
                      } else {
                        setPendingMode(null)
                        save.mutate({ mode })
                      }
                    }}
                  />
                  <span className="stack" style={{ gap: '0.2rem' }}>
                    <strong>{automationModeLabel(mode)}</strong>
                    <span className="small muted">{automationModeDescription(mode)}</span>
                  </span>
                </label>
              ))}
            </div>

            {pendingMode === 'automatic' ? (
              <div
                className="alert alert-warn"
                // A group, not an alert: this is a prompt the user opened, not
                // a message interrupting them - and two `role="alert"` regions
                // on one page make neither of them findable.
                role="group"
                aria-labelledby="automatic-confirm-title"
                data-testid="automatic-confirm"
              >
                <strong id="automatic-confirm-title">
                  Automatische Archivierung aktivieren?
                </strong>
                <p className="small">
                  Vollständig geprüfte Dokumente werden danach ohne Rückfrage lokal
                  archiviert. Unsichere oder widersprüchliche Fälle werden weiterhin
                  niemals automatisch archiviert. Die E-Mails in Microsoft 365 bleiben
                  unverändert.
                </p>
                <div className="row">
                  <button
                    type="button"
                    className="primary"
                    disabled={busy}
                    data-testid="confirm-automatic"
                    onClick={() =>
                      save.mutate({
                        mode: 'automatic',
                        confirm_automatic: true,
                        auto_archive_enabled: true,
                      })
                    }
                  >
                    <IconCheck size={14} />
                    <span>Verstanden, aktivieren</span>
                  </button>
                  <button
                    type="button"
                    className="ghost"
                    disabled={busy}
                    onClick={() => setPendingMode(null)}
                  >
                    Abbrechen
                  </button>
                </div>
              </div>
            ) : null}

            {!mayManage ? (
              <p className="small faint" style={{ marginTop: '0.75rem' }}>
                Ihre Rolle erlaubt keine Änderung der Automatisierung.
              </p>
            ) : null}
          </section>

          {/* --------------------------------------------- synchronisation -- */}
          <section className="card">
            <div className="card-header">
              <div className="card-title">
                <IconClock size={17} />
                <h2 style={{ margin: 0 }}>Hintergrundsynchronisation</h2>
              </div>
            </div>

            <div className="stack">
              <label className="row" style={{ gap: '0.6rem' }}>
                <input
                  type="checkbox"
                  checked={current.sync_enabled}
                  disabled={!mayManage || busy}
                  onChange={(event) => save.mutate({ sync_enabled: event.target.checked })}
                  data-testid="sync-enabled"
                />
                <span>E-Mails regelmäßig automatisch abrufen</span>
              </label>

              <label>
                <span>
                  Intervall in Minuten (mindestens {current.minimum_sync_interval_minutes})
                </span>
                <input
                  type="number"
                  min={current.minimum_sync_interval_minutes}
                  max={1440}
                  value={interval ?? current.sync_interval_minutes}
                  disabled={!mayManage || busy}
                  data-testid="sync-interval"
                  onChange={(event) => setIntervalMinutes(Number(event.target.value))}
                  onBlur={() => {
                    if (interval !== null && interval !== current.sync_interval_minutes) {
                      save.mutate({ sync_interval_minutes: interval })
                    }
                  }}
                />
              </label>

              <label className="row" style={{ gap: '0.6rem' }}>
                <input
                  type="checkbox"
                  checked={current.auto_process_attachments}
                  disabled={!mayManage || busy}
                  onChange={(event) =>
                    save.mutate({ auto_process_attachments: event.target.checked })
                  }
                  data-testid="auto-process"
                />
                <span>Relevante Anhänge automatisch verarbeiten</span>
              </label>
            </div>

            <div className="row" style={{ marginTop: '1rem' }}>
              <button
                type="button"
                disabled={busy}
                onClick={() => sync.mutate()}
                data-testid="start-sync"
              >
                <IconRefresh size={14} />
                <span>{sync.isPending ? 'Wird eingeplant …' : 'Jetzt synchronisieren'}</span>
              </button>
              {mayManage ? (
                <button
                  type="button"
                  className="ghost"
                  disabled={busy}
                  onClick={() => backfill.mutate()}
                  data-testid="start-backfill"
                >
                  <IconSearch size={14} />
                  <span>Bestehende E-Mails nachverarbeiten</span>
                </button>
              ) : null}
            </div>
            <p className="small faint" style={{ marginTop: '0.6rem' }}>
              Die Nachverarbeitung analysiert nur. Sie archiviert nichts rückwirkend.
            </p>
          </section>

          {/* ----------------------------------------------------- status -- */}
          <section className="card">
            <div className="card-header">
              <div className="card-title">
                <h2 style={{ margin: 0 }}>Letzter Lauf</h2>
              </div>
              {status.data ? (
                <span className="small faint">
                  {status.data.pending_discovery} E-Mails noch ohne Anhangsprüfung
                </span>
              ) : null}
            </div>

            {status.isPending ? <LoadingRow /> : null}
            {status.isError ? (
              <PanelUnavailable
                testId="status-unavailable"
                message="Der Stand der Synchronisation konnte nicht geladen werden."
                onRetry={() => void status.refetch()}
              />
            ) : null}
            {status.data && status.data.mailboxes.length === 0 ? (
              <EmptyState
                title="Kein Postfach eingerichtet"
                detail="Verbinden Sie Microsoft 365 und aktivieren Sie ein Postfach."
              />
            ) : null}

            {status.data && status.data.mailboxes.length > 0 ? (
              <div className="table-wrap">
                <table data-testid="sync-status">
                  <thead>
                    <tr>
                      <th scope="col">Postfach</th>
                      <th scope="col">Letzter Start</th>
                      <th scope="col">Letzter Erfolg</th>
                      <th scope="col">Nächster Lauf</th>
                      <th scope="col">Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {status.data.mailboxes.map((mailbox) => (
                      <tr key={mailbox.mailbox_id}>
                        <td className="mono">{mailbox.address}</td>
                        <td className="small">
                          {formatDateTime(mailbox.last_sync_started_at)}
                        </td>
                        <td className="small">
                          {formatDateTime(mailbox.last_successful_sync_at)}
                        </td>
                        <td className="small">{formatDateTime(mailbox.next_due_at)}</td>
                        <td>
                          {mailbox.running ? (
                            <StatusBadge status="running" label="Läuft" />
                          ) : mailbox.last_error_code ? (
                            <span className="stack" style={{ gap: '0.2rem' }}>
                              <StatusBadge status="failed" label="Fehlgeschlagen" />
                              <span className="cell-sub mono">{mailbox.last_error_code}</span>
                            </span>
                          ) : (
                            <StatusBadge
                              status={mailbox.processing_enabled ? 'active' : 'disabled'}
                            />
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}
          </section>

          {/* ------------------------------------------------------- jobs -- */}
          <section className="card">
            <div className="card-header">
              <div className="card-title">
                <h2 style={{ margin: 0 }}>Hintergrundaufgaben</h2>
              </div>
              {jobs.data ? (
                <span className="small faint">{jobs.data.total} insgesamt</span>
              ) : null}
            </div>

            {jobs.isPending ? <LoadingRow /> : null}
            {jobs.isError ? (
              <PanelUnavailable
                testId="jobs-unavailable"
                message="Die Hintergrundaufgaben konnten nicht geladen werden."
                onRetry={() => void jobs.refetch()}
              />
            ) : null}
            {jobs.data && jobs.data.items.length === 0 ? (
              <p className="muted small">Derzeit sind keine Aufgaben eingeplant.</p>
            ) : null}

            {jobs.data && jobs.data.items.length > 0 ? (
              <div className="table-wrap">
                <table data-testid="job-table">
                  <thead>
                    <tr>
                      <th scope="col">Aufgabe</th>
                      <th scope="col">Status</th>
                      <th scope="col">Versuche</th>
                      <th scope="col">Zuletzt</th>
                      <th scope="col" className="sr-only-head">
                        Aktion
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {jobs.data.items.map((job) => (
                      <tr key={job.id} data-testid={`job-${job.id}`}>
                        <td>{jobTypeLabel(job.job_type)}</td>
                        <td>
                          <StatusBadge
                            status={job.status}
                            label={jobStatusLabel(job.status)}
                          />
                          {job.error_message ? (
                            <span className="cell-sub warn-inline">
                              <IconAlert size={12} />
                              {job.error_message}
                            </span>
                          ) : null}
                        </td>
                        <td className="cell-numeric small">
                          {job.attempts} / {job.max_attempts}
                        </td>
                        <td className="small faint">{formatDateTime(job.updated_at)}</td>
                        <td>
                          {job.status === 'dead' && mayManage ? (
                            <button
                              type="button"
                              className="small ghost"
                              disabled={busy}
                              onClick={() => retry.mutate(job.id)}
                              data-testid={`retry-${job.id}`}
                            >
                              <IconRefresh size={13} />
                              <span>Erneut versuchen</span>
                            </button>
                          ) : null}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}
          </section>
        </>
      ) : null}
    </PageShell>
  )
}

/**
 * A panel whose data could not be loaded says so, instead of spinning forever
 * or silently showing nothing. The details (message and reference) are in the
 * page banner; this states the consequence and offers the one useful action.
 */
function PanelUnavailable({
  message,
  testId,
  onRetry,
}: {
  message: string
  testId: string
  onRetry: () => void
}): JSX.Element {
  return (
    <div className="alert alert-error" role="alert" data-testid={testId}>
      <div className="row" style={{ justifyContent: 'space-between', gap: '0.75rem' }}>
        <span>{message} Es wird kein ungeprüfter Stand angezeigt.</span>
        <button type="button" className="ghost" onClick={onRetry}>
          Erneut laden
        </button>
      </div>
    </div>
  )
}
