/**
 * The dashboard.
 *
 * Six blocks under a header, and nothing else: four KPI cards, recent mail,
 * import status, the mailbox overview and the document analysis. Unlike the
 * listing screens it carries no outer frame - in the reference its panels sit
 * directly on the black body.
 *
 * The page is an *overview*, not a launcher. It deliberately holds no quick
 * actions, no footer link bar and no leftover metric strip: every one of those
 * pointed at a destination the sidebar already offers, and duplicated
 * navigation is what made the screen read as busy rather than curated. The
 * sidebar navigates; the dashboard reports.
 *
 * The layout comes from the approved `Dashboard.png`; the content comes from
 * the API. Where the two disagree the API wins, so two things the reference
 * shows are absent:
 *
 *   - the "↑ 12 % im Vergleich zu gestern" trend, because nothing returns a
 *     comparison against yesterday. The slot carries the real total instead.
 *   - a tick on the last pipeline stage, because no endpoint reports per-stage
 *     state. All four stages are drawn identically: the strip explains the
 *     pipeline, it does not report on it.
 */

import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'

import { api, buildQuery } from '@/api/client'
import type {
  DashboardMetric,
  DashboardSummary,
  Mailbox,
  MessageListItem,
  Page as ApiPage,
  ReviewQueueItem,
} from '@/api/types'
import { useAuth } from '@/auth/context'
import {
  IconArchive,
  IconCheck,
  IconDownload,
  IconFileText,
  IconInbox,
  IconMail,
  IconPaperclip,
  IconShield,
} from '@/components/icons'
import { ConnectionBadge, MailboxProviderMark } from '@/components/MailboxIdentity'
import { MojoraDataWave } from '@/components/MojoraDataWave'
import {
  ErrorBanner,
  LoadingRow,
  PageShell,
  Panel,
} from '@/components/ui'
import { formatDateTime } from '@/lib/format'
import { connectionFor } from '@/lib/mailProvider'
import {
  backendMessage,
  formatNumber,
  statusLabel,
} from '@/lib/labels'

/* ---------------------------------------------------------- KPI cards -- */

interface KpiCardProps {
  title: string
  metric: DashboardMetric | undefined
  note: string
  icon: JSX.Element
  /** The one gold reading on the page. */
  lead?: boolean
}

function KpiCard({ title, metric, note, icon, lead = false }: KpiCardProps): JSX.Element | null {
  if (!metric) return null

  return (
    <div className="kpi-card" data-testid={`metric-${metric.key}`}>
      <div className="kpi-card-body">
        <div className="kpi-card-title">{title}</div>
        {metric.available ? (
          <div className={`kpi-card-value${lead ? ' is-lead' : ''}`}>
            {formatNumber(metric.value ?? 0)}
          </div>
        ) : (
          <div className="kpi-card-value unavailable">Noch nicht verfügbar</div>
        )}
        <div className={`kpi-card-note${lead && metric.available ? ' is-lead' : ''}`}>
          {metric.available ? note : backendMessage(metric.reason ?? '')}
        </div>
      </div>
      <span className="kpi-card-icon" aria-hidden="true">
        {icon}
      </span>
    </div>
  )
}

/* --------------------------------------------------- document analysis -- */

/**
 * The document distribution.
 *
 * `pending_reviews` and `documents_detected` are reported unavailable by the
 * summary endpoint, so the counts come from the document list itself: one
 * `page_size=1` request per state, reading `total`. Three small requests for
 * three real numbers, rather than one invented one.
 */
const DOCUMENT_BUCKETS = [
  { key: 'needs_review', label: 'In Prüfung', colour: 'var(--mf-amber)' },
  { key: 'ready_to_archive', label: 'Bereit zur Archivierung', colour: 'var(--mf-gold)' },
  { key: 'archived', label: 'Abgeschlossen', colour: 'var(--mf-green)' },
] as const

function DocumentDonut({ counts }: { counts: number[] }): JSX.Element {
  const buckets = DOCUMENT_BUCKETS.map((bucket, index) => ({
    ...bucket,
    count: counts[index] ?? 0,
  }))
  const total = buckets.reduce((sum, bucket) => sum + bucket.count, 0)

  const radius = 68
  const circumference = 2 * Math.PI * radius

  // Each arc starts where the previous one ended.
  let consumed = 0
  const segments = buckets.map((bucket) => {
    const share = total > 0 ? bucket.count / total : 0
    const segment = {
      key: bucket.key,
      colour: bucket.colour,
      length: circumference * share,
      offset: -circumference * consumed,
    }
    consumed += share
    return segment
  })

  return (
    <div className="donut-layout">
      <div className="donut">
        <svg viewBox="0 0 168 168" focusable="false" aria-hidden="true">
          <circle className="donut-track" cx="84" cy="84" r={radius} strokeWidth="10" />
          {segments.map((segment) =>
            segment.length > 0 ? (
              <circle
                key={segment.key}
                className="donut-segment"
                cx="84"
                cy="84"
                r={radius}
                strokeWidth="10"
                stroke={segment.colour}
                strokeDasharray={`${segment.length} ${circumference - segment.length}`}
                strokeDashoffset={segment.offset}
              />
            ) : null,
          )}
        </svg>
        <div className="donut-centre">
          <span className="donut-value">{formatNumber(total)}</span>
          <span className="donut-caption">{total === 1 ? 'Dokument' : 'Dokumente'}</span>
        </div>
      </div>

      <ul className="donut-legend">
        {buckets.map((bucket) => (
          <li key={bucket.key} style={{ color: bucket.colour }}>
            <span className="swatch" aria-hidden="true" />
            <span className="muted">{bucket.label}</span>
            <span className="legend-count">{formatNumber(bucket.count)}</span>
            <span className="legend-share">
              {total > 0 ? Math.round((bucket.count / total) * 100) : 0} %
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}

/* -------------------------------------------------------------- page --- */

function initials(name: string | null, address: string | null): string {
  const source = name ?? address ?? '?'
  const parts = source.split(/[\s._@-]+/).filter(Boolean)
  return parts.slice(0, 2).map((part) => part[0]?.toUpperCase() ?? '').join('') || '?'
}

const IMPORTANCE_LABEL: Record<string, string> = {
  high: 'Hoch',
  normal: 'Mittel',
  low: 'Niedrig',
}

export function DashboardPage(): JSX.Element {
  const { activeTenant, user, can } = useAuth()

  const query = useQuery({
    queryKey: ['dashboard', activeTenant?.tenant_id],
    queryFn: () => api.get<DashboardSummary>('/dashboard/summary'),
  })

  const recentMessages = useQuery({
    queryKey: ['dashboard-recent-messages', activeTenant?.tenant_id],
    queryFn: () => api.get<ApiPage<MessageListItem>>('/messages?page=1&page_size=5'),
    enabled: can('message:read'),
  })

  // Fetched wide rather than to the five that are shown, because the mail feed
  // resolves its mailbox column against the same list.
  const mailboxes = useQuery({
    queryKey: ['dashboard-mailboxes', activeTenant?.tenant_id],
    queryFn: () => api.get<ApiPage<Mailbox>>('/mailboxes?page=1&page_size=100'),
    enabled: can('mailbox:read'),
  })

  const mailboxAddress = (id: string): string =>
    mailboxes.data?.items.find((mailbox) => mailbox.id === id)?.address ?? ''

  const documentCounts = useQuery({
    queryKey: ['dashboard-document-counts', activeTenant?.tenant_id],
    queryFn: async () => {
      const pages = await Promise.all(
        DOCUMENT_BUCKETS.map((bucket) =>
          api.get<ApiPage<ReviewQueueItem>>(
            `/documents${buildQuery({ page: 1, page_size: 1, processing_status: bucket.key })}`,
          ),
        ),
      )
      return pages.map((page) => page.total)
    },
    enabled: can('document:read'),
  })

  const summary = query.data
  const metrics = summary?.metrics ?? []
  const byKey = new Map(metrics.map((metric) => [metric.key, metric]))
  const reading = (key: string): number | null => {
    const metric = byKey.get(key)
    return metric?.available ? metric.value : null
  }

  const messagesTotal = reading('messages_total')
  const mailboxTotal = reading('mailboxes')
  const mailboxEnabled = reading('mailboxes_enabled')
  const syncErrors = reading('sync_errors')

  const firstName = user?.display_name?.split(/\s+/)[0]

  return (
    <PageShell
      title={firstName ? `Willkommen zurück, ${firstName}` : 'Dashboard'}
      description="Hier ist dein MailFlow-Überblick für heute."
      canvas={false}
      heroDecoration={<MojoraDataWave />}
    >
      <ErrorBanner error={query.error} />
      {query.isPending ? <LoadingRow /> : null}

      {summary ? (
        <>
          <div className="kpi-row">
            <KpiCard
              lead
              title="E-Mails heute"
              metric={byKey.get('messages_imported_today')}
              note={
                messagesTotal !== null
                  ? `${formatNumber(messagesTotal)} insgesamt importiert`
                  : 'Heute importiert'
              }
              icon={<IconMail size={22} />}
            />
            <KpiCard
              title="Importfehler"
              metric={byKey.get('sync_errors')}
              note={syncErrors === 0 ? 'Keine Fehler erkannt' : 'Fehlgeschlagene Läufe'}
              icon={<IconShield size={22} />}
            />
            <KpiCard
              title="Postfächer"
              metric={byKey.get('mailboxes')}
              note={
                mailboxEnabled !== null && mailboxTotal !== null && mailboxEnabled === mailboxTotal
                  ? 'Alle aktiv'
                  : `${formatNumber(mailboxEnabled ?? 0)} aktiv`
              }
              icon={<IconInbox size={22} />}
            />
            <KpiCard
              title="Anhänge"
              metric={byKey.get('attachments_total')}
              note="Insgesamt erfasst"
              icon={<IconPaperclip size={22} />}
            />
          </div>

          {/* Two independent stacks. Each panel is as tall as its own content;
              nothing here stretches to match the other column. */}
          <div className="dashboard-columns">
            {/* Mail intake: what arrived, and where it arrives from. */}
            <div className="dashboard-column">
              {can('message:read') ? (
                <Panel
                  title="Aktuelle E-Mails"
                  subtitle="Die neuesten importierten E-Mails"
                  actions={<Link to="/messages">Alle ansehen</Link>}
                >
                  {recentMessages.isPending ? <LoadingRow /> : null}
                  <ErrorBanner error={recentMessages.error} />
                  {recentMessages.data ? (
                    recentMessages.data.items.length === 0 ? (
                      <p className="small faint">
                        Sobald ein Import gelaufen ist, erscheinen die neuesten E-Mails hier.
                      </p>
                    ) : (
                      <ul className="mail-feed">
                        {recentMessages.data.items.map((message) => (
                          <li key={message.id}>
                            {/* Two tiers only: who and what on the left, when on
                                the right. The mailbox and the importance sit in
                                one muted meta line so the row has a single loud
                                element instead of five competing ones. */}
                            <Link to={`/messages/${message.id}`} className="mail-row">
                              <span className="mail-avatar" aria-hidden="true">
                                {initials(message.sender_name, message.sender_address)}
                              </span>
                              <span className="mail-main">
                                <span className="mail-sender truncate">
                                  {message.sender_name ?? message.sender_address ?? '—'}
                                </span>
                                <span className="mail-subject truncate">
                                  {message.subject || '(ohne Betreff)'}
                                </span>
                                <span className="mail-meta">
                                  <span className="truncate">
                                    {mailboxAddress(message.mailbox_id)}
                                  </span>
                                  {message.importance && message.importance !== 'normal' ? (
                                    <span
                                      className="mail-importance"
                                      data-importance={message.importance}
                                    >
                                      {IMPORTANCE_LABEL[message.importance]
                                        ?? message.importance}
                                    </span>
                                  ) : null}
                                </span>
                              </span>
                              <span className="mail-time">
                                {formatDateTime(message.received_at)}
                              </span>
                            </Link>
                          </li>
                        ))}
                      </ul>
                    )
                  ) : null}
                </Panel>
              ) : null}

              {can('mailbox:read') ? (
                // No tenant-wide Microsoft 365 state here: the integration page
                // owns it, and repeating it above a list whose rows each carry
                // their own connection made the panel say the same thing twice.
                <Panel
                  className="panel-secondary"
                  title="Postfächer-Übersicht"
                  subtitle={`${summary.connected_mailboxes} verbunden und aktiv`}
                  data-testid="dashboard-mailboxes"
                >
                  {mailboxes.isPending ? <LoadingRow /> : null}
                  <ErrorBanner error={mailboxes.error} />
                  {mailboxes.data ? (
                    mailboxes.data.items.length === 0 ? (
                      <p className="small faint">Noch kein Postfach konfiguriert.</p>
                    ) : (
                      <ul className="mail-feed">
                        {mailboxes.data.items.slice(0, 5).map((mailbox) => {
                          const { hint } = connectionFor(mailbox.status)
                          return (
                            <li key={mailbox.id}>
                              <div className="mailbox-row">
                                <MailboxProviderMark mailbox={mailbox} />
                                <span className="mailbox-main">
                                  <span className="mailbox-address">{mailbox.address}</span>
                                  {hint ? (
                                    <span className="mailbox-hint">{hint}</span>
                                  ) : null}
                                </span>
                                <span className="tag">{statusLabel(mailbox.mailbox_type)}</span>
                                <ConnectionBadge status={mailbox.status} />
                              </div>
                            </li>
                          )
                        })}
                      </ul>
                    )
                  ) : null}

                  {/* The panel header carries the connection state, so the link
                      to the full list sits down here - one thing to the right
                      of a heading, not two competing for it. */}
                  <div className="panel-footer">
                    <Link to="/mailboxes">Alle Postfächer anzeigen</Link>
                  </div>
                </Panel>
              ) : null}
            </div>

            {/* Processing: what happened to it, and what came out. */}
            <div className="dashboard-column">
              <Panel title="Import-Status" subtitle="Letzter erfolgreicher Import">
                <div className="import-stamp" data-testid="dashboard-last-sync">
                  {formatDateTime(summary.last_successful_sync_at)}
                </div>

                <div className="pipeline">
                  {[
                    { label: 'Lesen', icon: <IconDownload size={16} /> },
                    { label: 'Klassifizieren', icon: <IconFileText size={16} /> },
                    { label: 'Archivieren', icon: <IconArchive size={16} /> },
                    { label: 'Abgeschlossen', icon: <IconCheck size={16} /> },
                  ].map((step) => (
                    <div className="pipeline-step" key={step.label}>
                      <span className="pipeline-dot" aria-hidden="true">
                        {step.icon}
                      </span>
                      <span className="pipeline-label">{step.label}</span>
                    </div>
                  ))}
                </div>
              </Panel>

              {can('document:read') ? (
                <Panel
                  className="panel-secondary"
                  title="Dokumentenanalyse"
                  subtitle="Aktueller Status"
                >
                  {documentCounts.isPending ? <LoadingRow /> : null}
                  <ErrorBanner error={documentCounts.error} />
                  {documentCounts.data ? (
                    <DocumentDonut counts={documentCounts.data} />
                  ) : null}
                </Panel>
              ) : null}
            </div>
          </div>
        </>
      ) : null}
    </PageShell>
  )
}
