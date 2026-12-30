/**
 * The review queue: documents that need a person.
 *
 * Every number and every state on this page comes from a row the API returned.
 * There is no computed "estimated" anything - a queue that overstates progress
 * is worse than no queue.
 *
 * Two rules the filtering follows, both of them about not lying:
 *
 * * **Every filter is the server's.** `decision_state`, `blocked`, the customer,
 *   the project, the rule and the date window are query parameters the backend
 *   understands. Nothing is re-filtered in the browser, because a client-side
 *   approximation of a server rule is a queue that shows a different set than
 *   the one the release will act on.
 * * **A selection is a list of documents a person chose.** There is deliberately
 *   no "release everything open": the batch takes the ids that are ticked, and
 *   the count is always on screen.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'

import { api, buildQuery } from '@/api/client'
import type {
  Customer,
  DecisionState,
  Page,
  Project,
  ReviewQueueItem,
  RuleSummary,
} from '@/api/types'
import { useAuth } from '@/auth/context'
import { ActiveFilters } from '@/components/review/ActiveFilters'
import { BatchApprovalPanel } from '@/components/review/BatchApprovalPanel'
import { QueueStateBadge } from '@/components/review/QueueStateBadge'
import { IconAlert, IconFileText, IconRefresh } from '@/components/icons'
import {
  ConfidenceBadge,
  DataPagination,
  EmptyState,
  ErrorBanner,
  KpiBadge,
  PageShell,
  TableSkeleton,
} from '@/components/ui'
import { formatDateTime } from '@/lib/format'
import { decisionStateLabel, documentTypeLabel, formatMoney } from '@/lib/labels'
import {
  MAX_BATCH_SELECTION,
  describeFilters,
  filterRangeError,
  isPastTheEnd,
  isSelectable,
  selectionBlockedReason,
} from '@/lib/review'

/** The decision states a reviewer filters by, in the order they work through them. */
const DECISION_FILTERS: { value: DecisionState | ''; label: string }[] = [
  { value: '', label: 'Alle Zustände' },
  { value: 'ready_for_review', label: 'Prüfung erforderlich' },
  { value: 'ready_for_quick_approval', label: 'Bereit zur Freigabe' },
  { value: 'auto_archivable', label: 'Vollständig geprüft' },
  { value: 'blocked', label: 'Blockiert' },
  { value: 'archived', label: 'Archiviert' },
  { value: 'failed', label: 'Fehlgeschlagen' },
  { value: 'pending_processing', label: 'Noch nicht verarbeitet' },
]

/** Same options and default as the mail list, which is the reference. */
const PAGE_SIZE_OPTIONS = [10, 20, 50, 100]
const DEFAULT_PAGE_SIZE = 20

/** The query parameters the backend accepts, and this page therefore owns. */
const FILTER_KEYS = [
  'decision_state',
  'blocked',
  'customer_id',
  'project_id',
  'rule_id',
  'received_from',
  'received_to',
] as const

type FilterKey = (typeof FILTER_KEYS)[number]

export function ReviewQueuePage(): JSX.Element {
  const { activeTenant, can } = useAuth()
  // The filters live in the URL so that a reviewer who opens a document and
  // comes back lands on the same set, and so a queue view can be linked to.
  const [searchParams, setSearchParams] = useSearchParams()
  const [selected, setSelected] = useState<Map<string, ReviewQueueItem>>(new Map())
  const [batchOpen, setBatchOpen] = useState(false)
  const tableRef = useRef<HTMLDivElement>(null)

  const page = Math.max(1, Number(searchParams.get('page') ?? '1') || 1)
  const pageSize = PAGE_SIZE_OPTIONS.includes(Number(searchParams.get('page_size')))
    ? Number(searchParams.get('page_size'))
    : DEFAULT_PAGE_SIZE

  const filters = useMemo(() => {
    const current: Partial<Record<FilterKey, string>> = {}
    for (const key of FILTER_KEYS) {
      const value = searchParams.get(key)
      if (value) current[key] = value
    }
    return current
  }, [searchParams])

  const activeFilterCount = Object.keys(filters).length
  // A window that ends before it starts cannot match anything. Saying so beats
  // asking the server and rendering its empty answer as "no documents".
  const rangeError = filterRangeError(filters.received_from, filters.received_to)

  const update = useCallback(
    (changes: Record<string, string | null>, { resetPage = true } = {}) => {
      setSearchParams(
        (previous) => {
          const next = new URLSearchParams(previous)
          for (const [key, value] of Object.entries(changes)) {
            if (value === null || value === '') next.delete(key)
            else next.set(key, value)
          }
          if (resetPage) next.delete('page')
          return next
        },
        { replace: true },
      )
    },
    [setSearchParams],
  )

  const resetFilters = useCallback(
    () => update(Object.fromEntries(FILTER_KEYS.map((key) => [key, null]))),
    [update],
  )

  const query = useQuery({
    queryKey: ['documents', activeTenant?.tenant_id, filters, page, pageSize],
    queryFn: () =>
      api.get<Page<ReviewQueueItem>>(
        `/documents${buildQuery({ page, page_size: pageSize, ...filters })}`,
      ),
    // An impossible window is answered here rather than by the server.
    enabled: rangeError === null,
  })

  // The pickers. Loaded only for a user who may read them, and only as the
  // filter bar needs them - the queue itself never depends on them resolving.
  const customers = useQuery({
    queryKey: ['customers', 'queue-filter', activeTenant?.tenant_id],
    queryFn: () =>
      api.get<Page<Customer>>(`/customers${buildQuery({ page_size: 200, status: 'active' })}`),
    enabled: can('customer:read'),
  })
  const projects = useQuery({
    queryKey: ['projects', 'queue-filter', activeTenant?.tenant_id],
    queryFn: () => api.get<Page<Project>>(`/projects${buildQuery({ page_size: 200 })}`),
    enabled: can('project:read'),
  })
  const rules = useQuery({
    queryKey: ['rules', 'queue-filter', activeTenant?.tenant_id],
    queryFn: () => api.get<Page<RuleSummary>>(`/rules${buildQuery({ page_size: 200 })}`),
    enabled: can('rule:read'),
  })

  const items = query.data?.items ?? []
  const customerNames = useMemo(
    () => new Map((customers.data?.items ?? []).map((entry) => [entry.id, entry.name])),
    [customers.data],
  )
  const projectNames = useMemo(
    () => new Map((projects.data?.items ?? []).map((entry) => [entry.id, entry.name])),
    [projects.data],
  )
  const ruleNames = useMemo(
    () => new Map((rules.data?.items ?? []).map((rule) => [rule.id, rule.name])),
    [rules.data],
  )
  const describedFilters = useMemo(
    () =>
      describeFilters(filters, {
        customers: customerNames,
        projects: projectNames,
        rules: ruleNames,
      }),
    [filters, customerNames, projectNames, ruleNames],
  )

  // A page number can outlive the rows it referred to - a bookmark on page 7
  // after the queue was worked off. That is a different thing from an empty
  // queue and must not be reported as one.
  const pastTheEnd = query.data
    ? isPastTheEnd(page, query.data.total, pageSize, items.length)
    : false

  const selectableOnPage = items.filter(isSelectable)
  const allOnPageSelected =
    selectableOnPage.length > 0 && selectableOnPage.every((item) => selected.has(item.analysis_id))

  function toggle(item: ReviewQueueItem): void {
    setSelected((previous) => {
      const next = new Map(previous)
      if (next.has(item.analysis_id)) next.delete(item.analysis_id)
      else if (next.size < MAX_BATCH_SELECTION) next.set(item.analysis_id, item)
      return next
    })
  }

  function togglePage(): void {
    setSelected((previous) => {
      const next = new Map(previous)
      if (allOnPageSelected) {
        for (const item of selectableOnPage) next.delete(item.analysis_id)
      } else {
        for (const item of selectableOnPage) {
          if (next.size >= MAX_BATCH_SELECTION) break
          next.set(item.analysis_id, item)
        }
      }
      return next
    })
  }

  const atLimit = selected.size >= MAX_BATCH_SELECTION

  /**
   * A changed filter is a different question, so the answer to the old one is
   * dropped with it. Keeping a selection made under other filters would leave
   * documents ticked that the reviewer can no longer see, which is exactly the
   * hidden selection a batch must never be built from.
   *
   * Paging is deliberately *not* included: the same filter, further down the
   * same list, is still the same question - and how many of those rows are off
   * screen is stated below rather than left to be discovered.
   */
  const filterFingerprint = JSON.stringify(filters)
  const lastFingerprint = useRef(filterFingerprint)
  useEffect(() => {
    if (lastFingerprint.current === filterFingerprint) return
    lastFingerprint.current = filterFingerprint
    setSelected(new Map())
  }, [filterFingerprint])

  // What the document link hands back so "Zurück" returns to this exact list.
  const queryString = searchParams.toString() ? `?${searchParams.toString()}` : ''

  const visibleIds = new Set(items.map((item) => item.analysis_id))
  const selectedOffPage = [...selected.keys()].filter((id) => !visibleIds.has(id)).length

  return (
    <PageShell
      title="Dokumentprüfung"
      description="Erkannte Dokumente aus importierten E-Mails prüfen und freigeben"
      actions={
        query.data ? (
          <KpiBadge
            value={query.data.total}
            label="Dokumente"
            singular="Dokument"
            icon={<IconFileText size={22} />}
          />
        ) : null
      }
    >
      <section className="queue-filters" aria-label="Filter">
        <div className="queue-filter-grid">
          <label>
            <span>Zustand</span>
            <select
              value={filters.decision_state ?? ''}
              onChange={(event) => update({ decision_state: event.target.value })}
            >
              {DECISION_FILTERS.map((option) => (
                <option key={option.value || 'all'} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>

          <label>
            <span>Blockade</span>
            <select
              value={filters.blocked ?? ''}
              onChange={(event) => update({ blocked: event.target.value })}
            >
              <option value="">Alle</option>
              <option value="true">Nur blockierte</option>
              <option value="false">Ohne Blockade</option>
            </select>
          </label>

          <label>
            <span>Kunde</span>
            <select
              value={filters.customer_id ?? ''}
              disabled={!can('customer:read')}
              onChange={(event) => update({ customer_id: event.target.value })}
            >
              <option value="">Alle Kunden</option>
              {(customers.data?.items ?? []).map((customer) => (
                <option key={customer.id} value={customer.id}>
                  {customer.name}
                </option>
              ))}
            </select>
          </label>

          <label>
            <span>Projekt</span>
            <select
              value={filters.project_id ?? ''}
              disabled={!can('project:read')}
              onChange={(event) => update({ project_id: event.target.value })}
            >
              <option value="">Alle Projekte</option>
              {(projects.data?.items ?? [])
                .filter(
                  (project) =>
                    !filters.customer_id || project.customer_id === filters.customer_id,
                )
                .map((project) => (
                  <option key={project.id} value={project.id}>
                    {project.name}
                  </option>
                ))}
            </select>
          </label>

          <label>
            <span>Regel</span>
            <select
              value={filters.rule_id ?? ''}
              disabled={!can('rule:read')}
              onChange={(event) => update({ rule_id: event.target.value })}
            >
              <option value="">Alle Regeln</option>
              {(rules.data?.items ?? []).map((rule) => (
                <option key={rule.id} value={rule.id}>
                  {rule.name}
                </option>
              ))}
            </select>
          </label>

          <label>
            <span>Eingang ab</span>
            <input
              type="date"
              value={(filters.received_from ?? '').slice(0, 10)}
              onChange={(event) =>
                update({
                  received_from: event.target.value ? `${event.target.value}T00:00:00Z` : null,
                })
              }
            />
          </label>

          <label>
            <span>Eingang bis</span>
            <input
              type="date"
              value={(filters.received_to ?? '').slice(0, 10)}
              onChange={(event) =>
                update({
                  received_to: event.target.value ? `${event.target.value}T23:59:59Z` : null,
                })
              }
            />
          </label>
        </div>

        <div className="queue-filter-actions">
          <span className="small faint" data-testid="active-filter-count">
            {activeFilterCount === 0
              ? 'Kein Filter aktiv'
              : `${activeFilterCount} Filter aktiv`}
          </span>
          <button
            type="button"
            className="ghost small"
            disabled={query.isFetching}
            data-testid="reload-queue"
            onClick={() => void query.refetch()}
          >
            <IconRefresh size={13} />
            <span>Neu laden</span>
          </button>
        </div>
      </section>

      <ActiveFilters
        filters={describedFilters}
        onRemove={(key) => update({ [key]: null })}
        onReset={resetFilters}
      />

      {rangeError ? (
        <div className="alert alert-warn" role="status" data-testid="filter-range-error">
          <strong>{rangeError}</strong>
        </div>
      ) : null}

      {selectedOffPage > 0 ? (
        <p className="small faint" data-testid="selection-off-page">
          {selectedOffPage} der ausgewählten Dokumente {selectedOffPage === 1 ? 'liegt' : 'liegen'}{' '}
          auf einer anderen Seite dieser Liste. Ein Filterwechsel hebt die Auswahl auf.
        </p>
      ) : null}

      {can('document:archive') ? (
        <BatchApprovalPanel
          selected={selected}
          open={batchOpen}
          atLimit={atLimit}
          onOpenChange={setBatchOpen}
          onClear={() => setSelected(new Map())}
          onFinished={() => {
            setSelected(new Map())
            void query.refetch()
          }}
        />
      ) : null}

      <ErrorBanner error={query.error} />
      {query.isPending && !rangeError ? <TableSkeleton /> : null}

      {/* Three different nothings, and each says which one it is. */}
      {query.data && items.length === 0 && pastTheEnd ? (
        <EmptyState
          title="Diese Seite gibt es nicht mehr"
          detail={
            `Die Warteschlange umfasst derzeit ${query.data.total} Dokument`
            + `${query.data.total === 1 ? '' : 'e'}. Die aufgerufene Seite liegt dahinter -`
            + ' vermutlich wurde inzwischen abgearbeitet, worauf sie zeigte.'
          }
          action={
            <button
              type="button"
              className="ghost"
              data-testid="back-to-first-page"
              onClick={() => update({ page: null })}
            >
              Zur ersten Seite
            </button>
          }
        />
      ) : query.data && items.length === 0 ? (
        <EmptyState
          title={
            activeFilterCount === 0
              ? 'Keine Dokumente zur Prüfung'
              : 'Keine Treffer für diese Filter'
          }
          detail={
            activeFilterCount === 0
              ? 'Öffnen Sie eine importierte E-Mail und starten Sie dort die Verarbeitung eines Anhangs.'
              : 'Die Warteschlange enthält Dokumente, aber keines passt zu den aktiven Filtern.'
          }
          action={
            activeFilterCount === 0 ? (
              <Link to="/messages">Zu den E-Mails</Link>
            ) : (
              <button
                type="button"
                className="ghost"
                data-testid="reset-filters-empty"
                onClick={resetFilters}
              >
                Filter zurücksetzen
              </button>
            )
          }
        />
      ) : null}

      {items.length > 0 ? (
        <div className="table-wrap is-scrollable" ref={tableRef}>
          <table data-testid="review-queue">
            <thead>
              <tr>
                {can('document:archive') ? (
                  <th scope="col" className="cell-select">
                    <label className="checkbox-cell">
                      <input
                        type="checkbox"
                        checked={allOnPageSelected}
                        disabled={selectableOnPage.length === 0}
                        aria-label="Alle freigabefähigen Dokumente dieser Seite auswählen"
                        data-testid="select-page"
                        onChange={togglePage}
                      />
                    </label>
                  </th>
                ) : null}
                <th scope="col">Dokument</th>
                <th scope="col">Typ</th>
                <th scope="col">Absender</th>
                <th scope="col">Zustand</th>
                <th scope="col">Kunde / Projekt</th>
                <th scope="col">Regel</th>
                <th scope="col">Rechnung</th>
                <th scope="col">Eingang</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => {
                const blockedReason = selectionBlockedReason(item)
                const isChecked = selected.has(item.analysis_id)
                return (
                  <tr
                    key={item.analysis_id}
                    data-testid={`queue-row-${item.analysis_id}`}
                    data-selected={isChecked ? 'true' : undefined}
                  >
                    {can('document:archive') ? (
                      <td className="cell-select">
                        <label className="checkbox-cell">
                          <input
                            type="checkbox"
                            checked={isChecked}
                            disabled={
                              blockedReason !== null || (atLimit && !isChecked)
                            }
                            aria-label={`${item.attachment_name} für die Sammelfreigabe auswählen`}
                            title={blockedReason ?? undefined}
                            data-testid={`select-${item.analysis_id}`}
                            onChange={() => toggle(item)}
                          />
                        </label>
                      </td>
                    ) : null}

                    <td>
                      <Link
                        to={`/documents/${item.analysis_id}`}
                        className="row-title"
                        // The queue's own query string travels with the link so
                        // the document can send the reviewer back to the list
                        // they were working, not to an unfiltered one.
                        state={{ queue: queryString }}
                      >
                        <IconFileText size={14} />
                        <span>{item.attachment_name}</span>
                      </Link>
                      <div className="small faint truncate">
                        {item.message_subject ?? 'Ohne Betreff'}
                      </div>
                    </td>

                    <td>
                      <div className="stack" style={{ gap: '0.35rem' }}>
                        <span>{documentTypeLabel(item.document_type)}</span>
                        <ConfidenceBadge value={item.confidence} />
                      </div>
                    </td>

                    <td className="small">
                      <span className="truncate" style={{ maxWidth: 200 }}>
                        {item.message_sender ?? 'Nicht bekannt'}
                      </span>
                    </td>

                    <td>
                      <div className="stack" style={{ gap: '0.35rem' }}>
                        <QueueStateBadge item={item} />
                        {item.blocking_reason_count > 0 ? (
                          <span className="small warn-inline">
                            <IconAlert size={12} />
                            {item.blocking_reason_count} Blockade
                            {item.blocking_reason_count === 1 ? '' : 'n'}
                          </span>
                        ) : null}
                        {item.warning_count > 0 ? (
                          <span className="small faint">
                            {item.warning_count} Hinweis
                            {item.warning_count === 1 ? '' : 'e'}
                          </span>
                        ) : null}
                      </div>
                    </td>

                    <td>
                      <div className="stack" style={{ gap: '0.15rem' }}>
                        <span>{item.proposed_customer_name ?? 'Nicht zugeordnet'}</span>
                        <span className="small faint">
                          {item.proposed_project_name ?? 'Nicht zugeordnet'}
                        </span>
                      </div>
                    </td>

                    <td className="small">
                      {item.applied_rule_id ? (
                        <div className="stack" style={{ gap: '0.15rem' }}>
                          <span className="truncate" style={{ maxWidth: 160 }}>
                            {ruleNames.get(item.applied_rule_id) ?? 'Regel angewendet'}
                          </span>
                          <span className="faint mono">
                            Version {item.applied_rule_version ?? '—'}
                          </span>
                        </div>
                      ) : (
                        <span className="faint">Nicht zugeordnet</span>
                      )}
                    </td>

                    <td className="cell-numeric">
                      <div className="stack" style={{ gap: '0.15rem' }}>
                        <span className="mono">{item.invoice_number ?? '—'}</span>
                        <span className="mono small faint">
                          {formatMoney(item.gross_amount, item.currency)}
                        </span>
                      </div>
                    </td>

                    <td className="small faint cell-numeric">
                      {formatDateTime(item.received_at)}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      ) : null}

      {items.length > 0 ? (
        <DataPagination
          page={page}
          pageSize={pageSize}
          total={query.data?.total ?? 0}
          pageSizeOptions={PAGE_SIZE_OPTIONS}
          busy={query.isFetching}
          scrollTargetRef={tableRef}
          onPageChange={(next) => update({ page: String(next) }, { resetPage: false })}
          onPageSizeChange={(next) => update({ page_size: String(next) })}
        />
      ) : null}

      <p className="small faint" data-testid="queue-legend">
        Zustände: {DECISION_FILTERS.filter((entry) => entry.value)
          .map((entry) => decisionStateLabel(entry.value as DecisionState))
          .filter((label, index, all) => all.indexOf(label) === index)
          .join(' · ')}
      </p>
    </PageShell>
  )
}
