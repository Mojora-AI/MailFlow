/**
 * The vocabulary the review workspace shares between the queue and the detail.
 *
 * Two things live here rather than in a component, because getting either wrong
 * is a correctness bug rather than a layout one:
 *
 * * **the idempotency key**, which must stay the same across a retry of the
 *   same business attempt and must change when the reviewer starts a new one;
 * * **the reading of a document's state**, which has to come from what the
 *   server said and never from a guess assembled in the browser.
 */

import { ApiError } from '@/api/client'
import { formatDate } from '@/lib/format'
import { decisionStateLabel } from '@/lib/labels'
import type {
  DecisionDetail,
  DecisionState,
  DocumentApprovalResult,
  ReviewQueueItem,
} from '@/api/types'

/**
 * The largest batch the backend accepts.
 *
 * Mirrors `approval.MAX_BATCH_SIZE` and `schemas.MAX_BATCH_APPROVAL`. The UI
 * enforces it so a reviewer is stopped while selecting rather than by a 422
 * after pressing the button - the server still enforces it, which is what
 * makes it a limit rather than a suggestion.
 */
export const MAX_BATCH_SELECTION = 50

/**
 * A fresh idempotency key.
 *
 * Shaped to what `normalise_idempotency_key` accepts: 8-200 characters from
 * `[A-Za-z0-9-_:.]`. `randomUUID` is available in every browser this app
 * supports and in jsdom; the fallback exists because a missing crypto API must
 * degrade to a working key rather than to an unusable release button.
 */
export function newIdempotencyKey(prefix: 'single' | 'batch'): string {
  const random =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`
  return `mf-${prefix}-${random}`
}

/* ------------------------------------------------------------ conflicts -- */

/** The document moved on under the reviewer's feet. */
export function isStaleConflict(error: unknown): boolean {
  return error instanceof ApiError && error.code === 'decision_out_of_date'
}

/** The document is filed; nothing about it may change any more. */
export function isArchivedConflict(error: unknown): boolean {
  return error instanceof ApiError && error.code === 'document_archived'
}

/**
 * The version the server says is current, read out of the conflict's details.
 *
 * `review.StaleDecisionError` puts `current=<n>` in a detail row so a client can
 * reload without a second round trip. Parsed defensively: a detail shape that
 * changed must produce "I do not know" rather than a wrong number that the UI
 * would then send back as if it were current.
 */
export function currentVersionFromConflict(error: unknown): number | null {
  if (!(error instanceof ApiError)) return null
  for (const detail of error.details) {
    const match = /^current=(\d+)$/.exec(detail.message?.trim() ?? '')
    if (match) {
      const parsed = Number(match[1])
      if (Number.isSafeInteger(parsed) && parsed > 0) return parsed
    }
  }
  return null
}

/* --------------------------------------------------------- queue states -- */

/**
 * How a queue row reads at a glance.
 *
 * `unevaluated` is not a failure - a document the automation never looked at is
 * a legitimate state and says so, rather than rendering an empty cell that
 * looks like a bug. `unsupported` is a settled answer of its own: a file type
 * the pipeline will not read, which is why it outranks the decision row.
 */
export type QueueState =
  | 'ready'
  | 'blocked'
  | 'review'
  | 'archived'
  | 'failed'
  | 'processing'
  | 'unsupported'
  | 'unevaluated'

const READY_STATES: ReadonlySet<DecisionState> = new Set<DecisionState>([
  'ready_for_quick_approval',
  'auto_archivable',
])

export function queueState(item: ReviewQueueItem): QueueState {
  if (item.archive_status === 'archived' || item.decision_state === 'archived') {
    return 'archived'
  }
  // A file type the pipeline will not look inside. It is a settled answer, not
  // a stage on the way to one, so it outranks "never evaluated".
  if (item.processing_status === 'unsupported') return 'unsupported'
  if (item.decision_state === null) return 'unevaluated'
  if (item.decision_state === 'failed') return 'failed'
  if (item.decision_state === 'blocked') return 'blocked'
  if (item.decision_state === 'pending_processing' || item.decision_state === 'processing') {
    return 'processing'
  }
  if (item.decision_state === 'archiving') return 'processing'
  if (READY_STATES.has(item.decision_state)) return 'ready'
  return 'review'
}

/**
 * Whether this row may be put into a batch at all.
 *
 * Deliberately permissive about everything except the two states where an
 * offer would be a lie: an archived document has nothing left to release, and a
 * document nobody evaluated has no version to quote. Everything else stays
 * selectable, because the preview is where a document finds out whether it
 * qualifies - the browser is not the authority on that.
 */
export function isSelectable(item: ReviewQueueItem): boolean {
  const state = queueState(item)
  return state !== 'archived' && state !== 'unevaluated' && state !== 'unsupported'
}

/**
 * Why a row cannot be selected, for the title and the screen reader.
 * `null` when it can.
 */
export function selectionBlockedReason(item: ReviewQueueItem): string | null {
  const state = queueState(item)
  if (state === 'archived') return 'Bereits archiviert'
  if (state === 'unsupported') return 'Dateityp wird nicht verarbeitet'
  if (state === 'unevaluated') return 'Noch nicht bewertet'
  return null
}

/* ------------------------------------------------------- queue filters --- */

/**
 * Why a filter combination cannot produce anything, in the reviewer's words.
 *
 * A window that ends before it starts is not "no documents found" - it is a
 * question nobody can answer. Saying so beats sending it to the server and
 * rendering the empty result as if the archive were empty.
 */
export function filterRangeError(
  from: string | undefined,
  to: string | undefined,
): string | null {
  if (!from || !to) return null
  // Both are ISO instants the page itself wrote, so a lexical compare is a
  // date compare; `Date` is only used to reject something unparseable.
  if (Number.isNaN(Date.parse(from)) || Number.isNaN(Date.parse(to))) return null
  if (Date.parse(from) <= Date.parse(to)) return null
  return 'Das Startdatum liegt nach dem Enddatum. Bitte den Zeitraum korrigieren.'
}

/**
 * The last page that can hold a row, given what the server reported.
 *
 * A page number in the URL can outlive the data it referred to - somebody
 * bookmarks page 7, the queue is worked off, and page 7 is now past the end.
 * That must read as "this page no longer exists", never as "the queue is empty".
 */
export function lastPage(total: number, pageSize: number): number {
  if (total <= 0 || pageSize <= 0) return 1
  return Math.max(1, Math.ceil(total / pageSize))
}

export function isPastTheEnd(
  page: number,
  total: number,
  pageSize: number,
  itemCount: number,
): boolean {
  return itemCount === 0 && total > 0 && page > lastPage(total, pageSize)
}

/** One filter, resolved to something a person recognises. */
export interface ActiveFilter {
  key: string
  label: string
  value: string
}

/**
 * Turn the raw query parameters into named filters.
 *
 * The id-shaped ones are resolved through the lists the page already loaded.
 * A filter whose id resolves to nothing is still shown - it is genuinely
 * narrowing the result, and hiding it would be the confusing option - but it is
 * described neutrally rather than with the raw id, which is not the reviewer's
 * vocabulary and, for a rule, not necessarily theirs to read.
 */
export function describeFilters(
  filters: Record<string, string | undefined>,
  names: {
    customers: Map<string, string>
    projects: Map<string, string>
    rules: Map<string, string>
  },
): ActiveFilter[] {
  const described: ActiveFilter[] = []
  const push = (key: string, label: string, value: string): void => {
    described.push({ key, label, value })
  }

  if (filters.decision_state) {
    push('decision_state', 'Zustand', decisionStateLabel(filters.decision_state))
  }
  if (filters.blocked) {
    push('blocked', 'Blockade', filters.blocked === 'true' ? 'Nur blockierte' : 'Ohne Blockade')
  }
  if (filters.customer_id) {
    push('customer_id', 'Kunde', names.customers.get(filters.customer_id) ?? 'Ausgewählter Kunde')
  }
  if (filters.project_id) {
    push('project_id', 'Projekt', names.projects.get(filters.project_id) ?? 'Ausgewähltes Projekt')
  }
  if (filters.rule_id) {
    push('rule_id', 'Regel', names.rules.get(filters.rule_id) ?? 'Ausgewählte Regel')
  }
  if (filters.received_from) {
    push('received_from', 'Eingang ab', formatDate(filters.received_from))
  }
  if (filters.received_to) {
    push('received_to', 'Eingang bis', formatDate(filters.received_to))
  }
  return described
}

/* -------------------------------------------------------- detail states -- */

/**
 * Whether the release button may be offered at all.
 *
 * "May be offered", never "will succeed": every gate is re-evaluated server
 * side immediately before the write, and this function only decides whether
 * showing an enabled button would be honest. When in doubt it offers the
 * button and lets the server refuse - the opposite (hiding a legitimate
 * action) leaves a reviewer with no way forward and no explanation.
 */
export function canOfferRelease(decision: DecisionDetail | null): boolean {
  if (decision === null) return false
  if (decision.state === 'archived') return false
  if (decision.locked) return false
  return decision.blocking_reasons.length === 0 && READY_STATES.has(decision.state)
}

/** The document is filed and every mutation on it must be refused. */
export function isArchived(decision: DecisionDetail | null): boolean {
  return decision?.state === 'archived'
}

/* -------------------------------------------------- batch result reading -- */

/** The tone a per-document batch result is rendered in. */
export function approvalTone(
  status: DocumentApprovalResult['status'],
): 'ok' | 'warn' | 'error' | 'info' {
  switch (status) {
    case 'archived':
      return 'ok'
    case 'already_archived':
      return 'info'
    case 'eligible':
      return 'info'
    case 'blocked':
    case 'stale':
      return 'warn'
    default:
      return 'error'
  }
}

/**
 * The counts a batch summary shows, from the response and nothing else.
 *
 * Recomputing them from `items` would be a second opinion the UI has no
 * business having: the server counted what it did, and a mismatch between the
 * two would be invisible.
 */
export interface BatchSummaryRow {
  key: string
  label: string
  value: number
  emphasis: boolean
}

export function batchSummaryRows(response: {
  selected: number
  archived: number
  already_archived: number
  blocked: number
  failed: number
  not_found: number
}): BatchSummaryRow[] {
  return [
    { key: 'selected', label: 'Ausgewählt', value: response.selected, emphasis: false },
    { key: 'archived', label: 'Archiviert', value: response.archived, emphasis: true },
    {
      key: 'already_archived',
      label: 'Bereits archiviert',
      value: response.already_archived,
      emphasis: false,
    },
    { key: 'blocked', label: 'Blockiert oder veraltet', value: response.blocked, emphasis: true },
    { key: 'failed', label: 'Fehlgeschlagen', value: response.failed, emphasis: true },
    { key: 'not_found', label: 'Nicht verfügbar', value: response.not_found, emphasis: false },
  ]
}
