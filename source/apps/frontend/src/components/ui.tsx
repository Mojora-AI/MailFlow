/**
 * The shared presentational vocabulary.
 *
 * Every page is built from these, which is what keeps ten screens looking like
 * one product. A component earns its place here once a second page needs it -
 * anything used once stays where it is used.
 */

import type { HTMLAttributes, ReactElement, ReactNode, RefObject } from 'react'

import { ApiError } from '@/api/client'
import {
  IconAlert,
  IconChevronLeft,
  IconChevronRight,
  IconChevronsRight,
  IconInboxEmpty,
  IconSearch,
} from '@/components/icons'
import { pageRangeLabel, paginationItems } from '@/lib/pagination'
import {
  backendMessage,
  confidenceBand,
  confidenceLabel,
  errorMessage,
  formatConfidence,
  statusLabel,
} from '@/lib/labels'

export function ErrorBanner({ error }: { error: unknown }): JSX.Element | null {
  if (!error) return null

  let message = 'Ein unerwarteter Fehler ist aufgetreten.'
  let correlationId: string | null = null
  let hint: string | null = null

  if (error instanceof ApiError) {
    message = errorMessage(error.code, error.message)
    correlationId = error.correlationId
    if (error.isForbidden) {
      hint = 'Ihre Rolle erlaubt diese Aktion nicht.'
    } else if (error.status === 404) {
      // The headline already says it does not exist; the hint adds the one
      // thing a reader needs, without repeating it.
      hint = 'Er wurde entfernt oder gehört nicht zu Ihrem Unternehmen.'
    } else if (error.details.length > 0) {
      hint = error.details
        .map((d) => [d.location, d.message].filter(Boolean).join(': '))
        .join(' · ')
    }
  } else if (error instanceof Error) {
    message = error.message
  }

  return (
    <div className="alert alert-error" role="alert">
      <div className="row" style={{ gap: '0.5rem', flexWrap: 'nowrap', alignItems: 'start' }}>
        <IconAlert size={16} />
        <div style={{ minWidth: 0 }}>
          <strong>{message}</strong>
          {hint ? <div className="small">{hint}</div> : null}
          {correlationId ? (
            <div className="small mono faint">Referenz: {correlationId}</div>
          ) : null}
        </div>
      </div>
    </div>
  )
}

export function EmptyState({
  title,
  detail,
  action,
}: {
  title: string
  detail?: string
  action?: ReactNode
}): JSX.Element {
  return (
    <div className="empty-state">
      <IconInboxEmpty size={26} />
      <div className="empty-state-title">{title}</div>
      {detail ? <p className="empty-state-detail">{detail}</p> : null}
      {action ? <div style={{ marginTop: '1rem' }}>{action}</div> : null}
    </div>
  )
}

export function LoadingRow({ label = 'Wird geladen …' }: { label?: string }): JSX.Element {
  return (
    <div className="loading-row" role="status">
      <span className="spinner" aria-hidden="true" />
      <span>{label}</span>
    </div>
  )
}

const BADGE_CLASS: Record<string, string> = {
  active: 'badge-ok',
  connected: 'badge-ok',
  success: 'badge-ok',
  succeeded: 'badge-ok',
  ok: 'badge-ok',
  imported: 'badge-ok',
  quarantined: 'badge-ok',
  completed: 'badge-ok',
  pending: 'badge-warn',
  pending_consent: 'badge-warn',
  degraded: 'badge-warn',
  reauthorization_required: 'badge-warn',
  invited: 'badge-warn',
  on_hold: 'badge-warn',
  partial: 'badge-warn',
  running: 'badge-info',
  updated: 'badge-info',
  metadata_only: 'badge-neutral',
  removed_at_source: 'badge-neutral',
  failure: 'badge-danger',
  failed: 'badge-danger',
  denied: 'badge-danger',
  error: 'badge-danger',
  disabled: 'badge-danger',
  revoked: 'badge-danger',
  blocked: 'badge-danger',
  too_large: 'badge-danger',
  // --- document workflow ---------------------------------------------------
  discovered: 'badge-neutral',
  stored: 'badge-info',
  analysed: 'badge-info',
  needs_review: 'badge-warn',
  ready_to_archive: 'badge-gold',
  archived: 'badge-ok',
  unsupported: 'badge-warn',
  proposed: 'badge-warn',
  confirmed: 'badge-ok',
  corrected: 'badge-ok',
  rejected: 'badge-danger',
  previewed: 'badge-neutral',
  ocr_unavailable: 'badge-warn',
  not_attempted: 'badge-neutral',
}

/**
 * A confidence value shown as a band plus the number.
 *
 * Both on purpose: the band is what a reviewer acts on, the number is what
 * makes the band checkable. A low confidence is never hidden - the whole point
 * of the workflow is that the reviewer sees how sure the system is.
 */
export function ConfidenceBadge({ value }: { value: number }): JSX.Element {
  const band = confidenceBand(value)
  const className = { high: 'badge-ok', medium: 'badge-warn', low: 'badge-danger' }[band]
  return (
    <span className={`badge ${className}`} data-confidence-band={band}>
      {confidenceLabel(value)} · {formatConfidence(value)}
    </span>
  )
}

/**
 * A state, rendered in German.
 *
 * `data-status` carries the untranslated value so that tests - and anything else
 * that needs the machine-readable state - do not depend on the display text.
 * The dot rendered by the CSS means the state is never carried by colour alone.
 */
export function StatusBadge({
  status,
  label,
}: {
  status: string
  label?: string
}): JSX.Element {
  const className = BADGE_CLASS[status] ?? 'badge-neutral'
  return (
    <span className={`badge ${className}`} data-status={status}>
      {label ?? statusLabel(status)}
    </span>
  )
}

/**
 * The footer of a data table: page size on the left, navigation on the right.
 *
 * The one pager in the product. It replaced a simpler Zurück/Weiter component
 * that the shorter listings used, once every one of them had been moved across
 * - two pagers meant two answers to "how many rows am I looking at", and the
 * shorter one had no way to change that number at all.
 */
export function DataPagination({
  page,
  pageSize,
  total,
  onPageChange,
  onPageSizeChange,
  pageSizeOptions = [10, 20, 50, 100],
  busy = false,
  scrollTargetRef,
}: {
  page: number
  pageSize: number
  total: number
  onPageChange: (page: number) => void
  onPageSizeChange: (pageSize: number) => void
  pageSizeOptions?: number[]
  /** Blocks the controls while a page is in flight, so one click is one request. */
  busy?: boolean
  /** Scrolled back into view after a page change, so the eye lands on row one. */
  scrollTargetRef?: RefObject<HTMLElement>
}): JSX.Element {
  const pages = Math.max(1, Math.ceil(total / pageSize))
  const current = Math.min(page, pages)

  function goTo(next: number): void {
    const target = Math.min(Math.max(next, 1), pages)
    if (target === current || busy) return
    onPageChange(target)

    // jsdom has no layout, so this is absent there - and it is a nicety, not a
    // behaviour worth failing a render over.
    const element = scrollTargetRef?.current
    if (element && typeof element.scrollIntoView === 'function') {
      const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
      element.scrollIntoView({ behavior: reduced ? 'auto' : 'smooth', block: 'start' })
    }
  }

  return (
    <nav className="data-pagination" aria-label="Seitennavigation">
      <div className="data-pagination-size">
        <select
          className="page-size-select"
          aria-label="Einträge pro Seite"
          value={pageSize}
          disabled={busy}
          onChange={(event) => onPageSizeChange(Number(event.target.value))}
        >
          {pageSizeOptions.map((option) => (
            <option key={option} value={option}>
              {option}
            </option>
          ))}
        </select>
        <span className="data-pagination-label">Einträge pro Seite</span>
      </div>

      <div className="data-pagination-nav">
        <span className="data-pagination-range" data-testid="pagination-range">
          {pageRangeLabel(current, pageSize, total)}
        </span>

        <button
          type="button"
          className="page-arrow"
          aria-label="Vorherige Seite"
          disabled={current <= 1 || busy}
          onClick={() => goTo(current - 1)}
        >
          <IconChevronLeft size={15} />
        </button>

        <ul className="page-list">
          {paginationItems(current, pages).map((item, index) =>
            item === 'gap' ? (
              <li key={`gap${index}`} className="page-gap" aria-hidden="true">
                …
              </li>
            ) : (
              <li key={item}>
                <button
                  type="button"
                  className={`page-number${item === current ? ' is-current' : ''}`}
                  aria-label={`Seite ${item}`}
                  aria-current={item === current ? 'page' : undefined}
                  disabled={busy}
                  onClick={() => goTo(item)}
                >
                  {item}
                </button>
              </li>
            ),
          )}
        </ul>

        <button
          type="button"
          className="page-arrow"
          aria-label="Nächste Seite"
          disabled={current >= pages || busy}
          onClick={() => goTo(current + 1)}
        >
          <IconChevronRight size={15} />
        </button>

        <button
          type="button"
          className="page-arrow"
          aria-label="Letzte Seite"
          disabled={current >= pages || busy}
          onClick={() => goTo(pages)}
        >
          <IconChevronsRight size={15} />
        </button>
      </div>
    </nav>
  )
}

export function PageHeader({
  title,
  description,
  actions,
}: {
  title: string
  description?: string
  actions?: ReactNode
}): JSX.Element {
  return (
    <header className="page-header">
      <div>
        <h1>{title}</h1>
        {description ? <p className="page-subtitle">{description}</p> : null}
      </div>
      {actions ? <div className="page-header-actions">{actions}</div> : null}
    </header>
  )
}

/**
 * A whole screen.
 *
 * `canvas` draws the large bounded plate the design uses everywhere: the title,
 * the filters and the tables sit inside one field instead of floating as loose
 * cards. The dashboard turns it off - it is already a composition of panels,
 * and a plate around panels reads as a box inside a box.
 *
 * Named `PageShell` rather than `Page`, because `Page<T>` is already the API's
 * pagination envelope and nearly every screen imports it.
 */
export function PageShell({
  title,
  description,
  actions,
  canvas = true,
  heroDecoration,
  children,
}: {
  title: string
  description?: string
  actions?: ReactNode
  canvas?: boolean
  /**
   * Artwork painted behind the page header. Only the dashboard uses it, and
   * only for the gold wave the reference puts there; it must be inert - no
   * pointer events, hidden from assistive technology.
   */
  heroDecoration?: ReactNode
  children: ReactNode
}): JSX.Element {
  if (heroDecoration) {
    return (
      <div className={canvas ? 'page page-canvas' : 'page'}>
        <div className="dash-hero">
          {heroDecoration}
          <PageHeader title={title} description={description} actions={actions} />
        </div>
        {children}
      </div>
    )
  }

  return (
    <div className={canvas ? 'page page-canvas' : 'page'}>
      <PageHeader title={title} description={description} actions={actions} />
      {children}
    </div>
  )
}

/**
 * A grouped region of a page.
 *
 * One panel per subject, not one per fact. `form` slightly enlarges the title,
 * which is what separates a "create something" panel from a listing.
 */
export function Panel({
  title,
  subtitle,
  icon,
  actions,
  note,
  form = false,
  className = '',
  children,
  ...rest
}: {
  title?: string
  /** The quiet line under the title, as the dashboard reference shows it. */
  subtitle?: string
  icon?: ReactElement
  actions?: ReactNode
  note?: string
  form?: boolean
  children: ReactNode
} & Omit<HTMLAttributes<HTMLElement>, 'title'>): JSX.Element {
  return (
    <section
      className={['panel', form ? 'panel-form' : '', className].filter(Boolean).join(' ')}
      {...rest}
    >
      {title ? (
        <div className="panel-header">
          <div className="panel-title">
            {icon ?? null}
            <div>
              <h2>{title}</h2>
              {subtitle ? <p className="panel-subtitle">{subtitle}</p> : null}
            </div>
          </div>
          {actions ? <div className="page-header-actions">{actions}</div> : null}
        </div>
      ) : null}
      {note ? <p className="panel-note">{note}</p> : null}
      {children}
    </section>
  )
}

/**
 * The single framed reading in a page header - "3 Dokumente", "89 Einträge".
 *
 * Deliberately not a card: it states the size of what is on screen, so it must
 * not compete with the title beside it.
 */
export function KpiBadge({
  value,
  label,
  singular,
  icon,
}: {
  value: number | string
  label: string
  /**
   * Used instead of `label` when the reading is exactly one. German has no
   * tolerable "1 Dokumente" the way English tolerates "1 item(s)", and this
   * badge sits next to a heading - a grammar slip there reads as carelessness
   * about everything else on the page.
   */
  singular?: string
  icon?: ReactElement
}): JSX.Element {
  const unit = value === 1 && singular ? singular : label
  return (
    <div className="kpi-badge">
      {icon ?? null}
      <span>
        <span className="kpi-badge-value">{value}</span>
        <span className="kpi-badge-label">{unit}</span>
      </span>
    </div>
  )
}

/** A search box with the magnifier inside it. */
export function SearchField({
  label,
  value,
  placeholder,
  onChange,
}: {
  label: string
  value: string
  placeholder?: string
  onChange: (value: string) => void
}): JSX.Element {
  return (
    <label className="search-field">
      <span className="visually-hidden">{label}</span>
      <input
        type="search"
        value={value}
        placeholder={placeholder ?? label}
        aria-label={label}
        onChange={(event) => onChange(event.target.value)}
      />
      <IconSearch size={16} />
    </label>
  )
}

/**
 * A row of mutually exclusive filters.
 *
 * `aria-pressed` rather than a radio group, because these are buttons that
 * re-query - the pressed state is what a screen reader needs to hear, and the
 * gold ring is not the only signal.
 */
export function FilterChips<T extends string>({
  label,
  options,
  value,
  onChange,
}: {
  label: string
  options: readonly { key: T; label: string }[]
  value: T
  onChange: (key: T) => void
}): JSX.Element {
  return (
    <div className="filter-bar" role="group" aria-label={label}>
      {options.map((option) => (
        <button
          key={option.key}
          type="button"
          className={`chip${option.key === value ? ' is-active' : ''}`}
          aria-pressed={option.key === value}
          onClick={() => onChange(option.key)}
        >
          {option.label}
        </button>
      ))}
    </div>
  )
}

/**
 * The placeholder a table shows while its first page is in flight.
 *
 * Preferred over a spinner for listings: it reserves the space the rows will
 * occupy, so the page does not jump when they arrive.
 */
export function TableSkeleton({ rows = 5 }: { rows?: number }): JSX.Element {
  return (
    <div className="table-wrap" aria-hidden="true">
      <div className="skeleton-table">
        {Array.from({ length: rows }, (_, index) => (
          <div
            key={index}
            className="skeleton skeleton-line"
            // A little variation stops the block reading as a striped pattern.
            style={{ width: `${[92, 76, 84, 68, 88, 72][index % 6]}%` }}
          />
        ))}
      </div>
    </div>
  )
}

/** A short, translated notice from the backend. */
export function Notice({
  children,
  tone = 'info',
}: {
  children: ReactNode
  tone?: 'info' | 'ok' | 'error'
}): JSX.Element {
  return (
    <div className={`alert alert-${tone}`} role="status">
      {children}
    </div>
  )
}

export function BackendNotice({ message }: { message: string }): JSX.Element {
  return <Notice>{backendMessage(message)}</Notice>
}
