/**
 * The review workspace.
 *
 * The page is built around one rule: the system proposes, a person decides.
 * Concretely that means the release button stays disabled until every
 * precondition the server reports is met, a confirmation dialog states in plain
 * words what is about to happen, and no success is shown before the server has
 * confirmed it.
 *
 * Three properties this page is responsible for, all of them about not
 * overwriting somebody else's work:
 *
 * * **Every mutation quotes the version it was written against.** The number
 *   comes from the decision the server last sent and is never invented. A write
 *   whose version disagrees is refused, and the refusal is shown as what it is -
 *   "somebody changed this" - rather than as a technical error.
 * * **A conflict never retries itself.** The current state is reloaded and the
 *   reviewer decides again. Replaying a mutation against a document that moved
 *   is precisely the overwrite the version exists to prevent.
 * * **One business attempt, one idempotency key.** A release that times out is
 *   retried with the *same* key, so the server replays its answer instead of
 *   archiving a second time.
 *
 * A low confidence is never hidden. That would defeat the purpose of showing one.
 */

import { useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom'

import { ApiError, api, buildQuery } from '@/api/client'
import type {
  ApproveDocumentResponse,
  ArchivePreview,
  DocumentDetail,
  InvoiceField,
  Page,
  ReviewStatus,
  RuleSummary,
} from '@/api/types'
import { useAuth } from '@/auth/context'
import {
  IconAlert,
  IconArchive,
  IconCheck,
  IconDownload,
  IconFileText,
  IconRefresh,
  IconX,
} from '@/components/icons'
import { AssignmentPicker } from '@/components/review/AssignmentPicker'
import { DecisionPanel } from '@/components/review/DecisionPanel'
import { ModalDialog } from '@/components/review/ModalDialog'
import {
  ConfidenceBadge,
  ErrorBanner,
  LoadingRow,
  Notice,
  PageShell,
  StatusBadge,
} from '@/components/ui'
import { formatDateTime } from '@/lib/format'
import {
  approvalStatusLabel,
  classificationMethodLabel,
  decisionStateLabel,
  documentTypeLabel,
  errorMessage,
  extractionStatusLabel,
  fieldSourceLabel,
  formatBytes,
  formatMoney,
  invoiceFieldLabel,
  processingStatusLabel,
  reviewStatusLabel,
} from '@/lib/labels'
import {
  canOfferRelease,
  currentVersionFromConflict,
  isArchived,
  isArchivedConflict,
  isStaleConflict,
  newIdempotencyKey,
} from '@/lib/review'

/** The fields shown in the invoice panel, in reading order. */
const INVOICE_FIELDS = [
  'invoice_number',
  'invoice_date',
  'service_date',
  'due_date',
  'issuer_name',
  'issuer_vat_id',
  'recipient_name',
  'recipient_vat_id',
  'customer_number',
  'order_number',
  'project_reference',
  'net_amount',
  'tax_amount',
  'gross_amount',
  'currency',
  'iban',
  'payment_reference',
] as const

const MONEY_FIELDS = new Set(['net_amount', 'tax_amount', 'gross_amount'])

/** What a conflict dialog is currently explaining. */
type Conflict =
  | { kind: 'stale'; serverVersion: number | null; action: string }
  | { kind: 'archived'; action: string }
  | null

export function DocumentReviewPage(): JSX.Element {
  const { analysisId = '' } = useParams()
  const { can, activeTenant } = useAuth()
  const queryClient = useQueryClient()
  const location = useLocation()
  const navigate = useNavigate()

  /**
   * Back to the queue as it was left.
   *
   * The queue keeps its filters and its page in the URL, and the row link
   * carries that query string across in `location.state`. Returning to a bare
   * `/review` would silently widen a filtered list, which reads as documents
   * having appeared while the reviewer was away.
   */
  const backToQueue =
    typeof (location.state as { queue?: unknown } | null)?.queue === 'string'
      ? `/review${(location.state as { queue: string }).queue}`
      : '/review'

  const [drafts, setDrafts] = useState<Map<string, string>>(new Map())
  // Which rows are currently in edit mode. Separate from `drafts` so a field a
  // reviewer opened but did not change still shows an input.
  const [editing, setEditing] = useState<Set<string>>(new Set())
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [conflict, setConflict] = useState<Conflict>(null)
  // `replayed` records that this answer arrived after the outcome had been
  // unknown - the same release reported again, not a second one.
  const [approval, setApproval] = useState<
    { result: ApproveDocumentResponse; replayed: boolean } | null
  >(null)
  /**
   * What the reviewer asked for while unsaved corrections were still open.
   *
   * Leaving the page or re-checking would both throw those edits away - the
   * re-check because the server would evaluate the document as it is stored,
   * not as it looks on screen. Neither is refused; both ask first.
   */
  const [pending, setPending] = useState<'recheck' | 'leave' | null>(null)
  /**
   * The release attempt that is running or has not been resolved yet.
   *
   * The key and the version are frozen *together*, and that pairing is the
   * whole point. The server's idempotency fingerprint is a hash of the document
   * id and the version the request named, so a retry that quotes a fresher
   * version is not recognised as the same attempt - it is refused as a recycled
   * key. Sending the live version on a retry would therefore turn "ask again
   * about the same release" into "a different request with a used key".
   *
   * Held in a ref because the value the request must use is the one that was
   * frozen, not the one the last render happened to see.
   */
  const attempt = useRef<{ key: string; lockVersion: number | null } | null>(null)
  /**
   * The server never answered, so nobody knows whether the release happened.
   *
   * Kept separate from any error state: this is not a failure, it is an unknown
   * outcome, and the only two safe moves from here are "ask what the state is"
   * and "repeat the same attempt".
   */
  const [uncertain, setUncertain] = useState(false)
  /**
   * A send is on its way right now.
   *
   * `release.isPending` says the same thing, but it is state: between the click
   * that starts the mutation and the render that disables the button there is a
   * gap, and a real double click fits inside it. The server deduplicates by key
   * either way, but a second request that only the receipt table stops is a
   * second request. This ref closes the gap synchronously.
   */
  const releaseInFlight = useRef(false)

  // Opening the document is what raises `review.opened` in the audit trail, so
  // this query is the audited act - not a side effect of rendering.
  const detail = useQuery({
    queryKey: ['document', analysisId],
    queryFn: () => api.get<DocumentDetail>(`/documents/${analysisId}`),
    enabled: Boolean(analysisId),
  })

  const decision = detail.data?.decision ?? null
  const lockVersion = decision?.lock_version ?? null
  const archived = isArchived(decision)

  // Where the document would go, in readable segments. Read-only: this call
  // writes nothing, and the release does not take its answer as an input - the
  // server re-derives the destination when it archives.
  const preview = useQuery({
    queryKey: ['document-preview', analysisId],
    queryFn: () => api.get<ArchivePreview>(`/documents/${analysisId}/archive-preview`),
    enabled: Boolean(analysisId) && can('document:read'),
  })

  // Only to put a name on the rule the decision names. A reviewer who may not
  // read rules simply sees "Regel angewendet" plus the version.
  const rules = useQuery({
    queryKey: ['rules', 'names', activeTenant?.tenant_id],
    queryFn: () => api.get<Page<RuleSummary>>(`/rules${buildQuery({ page_size: 200 })}`),
    enabled: can('rule:read') && Boolean(decision?.applied_rule_id),
  })

  const appliedRule = useMemo(
    () =>
      (rules.data?.items ?? []).find((rule) => rule.id === decision?.applied_rule_id) ?? null,
    [rules.data, decision?.applied_rule_id],
  )

  /** Take the server's answer as the new truth. Never a local patch. */
  function adopt(next: DocumentDetail): void {
    queryClient.setQueryData(['document', analysisId], next)
    void queryClient.invalidateQueries({ queryKey: ['document-preview', analysisId] })
    void queryClient.invalidateQueries({ queryKey: ['documents'] })
  }

  /**
   * Turn a refused write into an explanation, not a stack trace.
   *
   * The current state is reloaded so the page stops describing a document that
   * no longer exists in that shape. The reviewer's own edits are kept in the
   * draft map: throwing them away would punish them for someone else's timing.
   */
  function handleMutationError(error: unknown, action: string): void {
    if (isStaleConflict(error)) {
      setConflict({ kind: 'stale', serverVersion: currentVersionFromConflict(error), action })
      void detail.refetch()
    } else if (isArchivedConflict(error)) {
      setConflict({ kind: 'archived', action })
      void detail.refetch()
    }
  }

  const correct = useMutation({
    mutationFn: (corrections: { field_key: string; value: string | null }[]) =>
      api.patch<DocumentDetail>(`/documents/${analysisId}/invoice`, {
        corrections,
        expected_lock_version: lockVersion,
      }),
    onSuccess: (next) => {
      setDrafts(new Map())
      setEditing(new Set())
      adopt(next)
    },
    onError: (error) => handleMutationError(error, 'Feldkorrektur'),
  })

  const decide = useMutation({
    mutationFn: (payload: {
      decision: ReviewStatus
      customer_id?: string | null
      project_id?: string | null
      note?: string | null
    }) =>
      api.post<DocumentDetail>(`/documents/${analysisId}/assignment`, {
        ...payload,
        expected_lock_version: lockVersion,
      }),
    onSuccess: adopt,
    onError: (error) => handleMutationError(error, 'Zuordnung'),
  })

  const recheck = useMutation({
    mutationFn: () =>
      api.post<DocumentDetail>(`/documents/${analysisId}/recheck`, {
        expected_lock_version: lockVersion,
      }),
    onSuccess: adopt,
    onError: (error) => handleMutationError(error, 'Erneute Prüfung'),
  })

  const release = useMutation({
    mutationFn: () => {
      // One attempt, one key, one version - see the comment on `attempt`.
      const current = attempt.current ?? {
        key: newIdempotencyKey('single'),
        lockVersion,
      }
      attempt.current = current
      return api.post<ApproveDocumentResponse>(
        `/documents/${analysisId}/approve`,
        { expected_lock_version: current.lockVersion, confirmed: true },
        { headers: { 'Idempotency-Key': current.key } },
      )
    },
    onSuccess: (result) => {
      // The server has spoken; only now is anything reported as done - and a
      // failed record is reported as failed, not as success. A result that
      // arrives after an unknown outcome is the *same* release being reported
      // again, never a second one, so it is announced as such.
      setApproval({ result, replayed: uncertain })
      attempt.current = null
      setUncertain(false)
      setConfirmOpen(false)
      void detail.refetch()
      void queryClient.invalidateQueries({ queryKey: ['documents'] })
    },
    onError: (error) => {
      // Two kinds of "it did not work". Only one of them is an answer.
      //
      // A domain refusal - stale, blocked, archived, forbidden - is the server
      // saying it wrote nothing. Anything else is silence: no response at all,
      // or a 5xx that may equally have come from a proxy *after* the archive
      // was written. Both leave the outcome unknown, and both must therefore
      // keep the attempt alive rather than free the key for a second one.
      if (!(error instanceof ApiError) || error.status >= 500) {
        setUncertain(true)
        return
      }
      // The server answered and refused. A refusal writes no archive, so this
      // attempt is over and the next one may quote whatever state the refusal
      // left behind.
      attempt.current = null
      setUncertain(false)
      handleMutationError(error, 'Freigabe')
      // A refused release has already re-evaluated the document server side and
      // raised its version, so the page must stop showing the verdict that was
      // refused. This is the only way the new blockade becomes visible: the
      // refusal travels as an error and carries no document.
      void detail.refetch()
    },
    onSettled: () => {
      releaseInFlight.current = false
    },
  })

  const busy =
    correct.isPending || decide.isPending || release.isPending || recheck.isPending

  // An unknown outcome that the document itself settles. Once a reload shows
  // the document filed, the attempt is answered - by the state rather than by
  // the response - and the reviewer is told so instead of being left with a
  // retry button for work that is already done.
  useEffect(() => {
    if (!uncertain || !archived) return
    attempt.current = null
    setUncertain(false)
    setConfirmOpen(false)
  }, [uncertain, archived])

  // A reviewer who leaves with unsaved corrections should be asked. The guard
  // is the browser's, because a router-level one cannot cover a closed tab.
  useEffect(() => {
    if (drafts.size === 0) return
    function warn(event: BeforeUnloadEvent): void {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [drafts.size])

  if (detail.isPending) return <LoadingRow label="Dokument wird geladen …" />
  if (detail.error) {
    return (
      <DocumentUnavailable
        error={detail.error}
        backTo={backToQueue}
        onRetry={() => void detail.refetch()}
      />
    )
  }
  // No third branch: once the query is neither pending nor failed, the data is
  // present by the query type's own guarantee.

  const { analysis, attachment, invoice, assignment, archive: archiveRecord } = detail.data
  const fieldsByKey = new Map<string, InvoiceField>(
    (invoice?.fields ?? []).map((field) => [field.field_key, field]),
  )
  const editable = can('document:review') && !archived
  /**
   * Whether the release may be offered - decided by the automation verdict and
   * by nothing else.
   *
   * Deliberately *not* `archive-preview.releasable`. That flag answers the
   * older two-step question "is a confirmed assignment already on record", and
   * it is false for every document whose assignment the release itself would
   * confirm. Gating on it would hide the button on exactly the documents that
   * are ready. The preview is used for the destination and its warnings; the
   * decision is the authority on whether anything is blocking.
   */
  const offerRelease = canOfferRelease(decision)

  return (
    <PageShell
      title={attachment.name}
      description={`${documentTypeLabel(analysis.document_type)} · Version ${analysis.version}`}
      actions={
        <span className="row" style={{ gap: '0.5rem' }}>
          <StatusBadge
            status={attachment.processing_status}
            label={processingStatusLabel(attachment.processing_status)}
          />
          {attachment.downloadable && can('attachment:download') ? (
            <a
              className="button-like"
              href={`/api/v1/document-attachments/${attachment.id}/content`}
              download
            >
              <IconDownload size={14} />
              <span>Original herunterladen</span>
            </a>
          ) : null}
        </span>
      }
    >
      <p className="small muted">
        <Link
          to={backToQueue}
          data-testid="back-to-queue"
          onClick={(event) => {
            // Unsaved corrections get a question first; otherwise the router
            // handles the click exactly as it always did.
            if (drafts.size === 0) return
            event.preventDefault()
            setPending('leave')
          }}
        >
          Zurück zur Dokumentprüfung
        </Link>
        {' · '}
        <Link to={`/messages/${analysis.message_id}`}>Zur E-Mail</Link>
      </p>

      <DocumentSummary
        detail={detail.data}
        rule={appliedRule}
        blockingCount={decision?.blocking_reasons.length ?? 0}
      />

      {/* A refused write is explained by the conflict dialog, so the generic
          banner must not repeat it as a raw error. */}
      <ErrorBanner
        error={
          conflict
            ? null
            : (correct.error
              ?? decide.error
              // An unknown outcome is explained by the release dialog, in the
              // reviewer's words. The generic banner would put the raw
              // transport message ("Failed to fetch") on the page beside it and
              // read as a settled failure, which is precisely what nobody knows.
              ?? (uncertain ? null : release.error)
              ?? recheck.error)
        }
      />

      {/* Status messages are announced, not just drawn. */}
      <div aria-live="polite" data-testid="review-status">
        {archived ? (
          <Notice tone="ok">
            <strong>Dieses Dokument ist archiviert.</strong> Es kann nicht mehr
            geändert oder erneut freigegeben werden.
          </Notice>
        ) : null}

        {approval ? (
          <ApprovalResult result={approval.result} replayed={approval.replayed} />
        ) : null}

        {recheck.isSuccess && !recheck.isPending ? (
          <Notice tone="info">
            <strong>Erneute Prüfung abgeschlossen.</strong>{' '}
            {decision
              ? `Zustand: ${decisionStateLabel(decision.state)}. ${decision.blocking_reasons.length} Blockade${decision.blocking_reasons.length === 1 ? '' : 'n'}, ${decision.warnings.length} Hinweis${decision.warnings.length === 1 ? '' : 'e'}.`
              : ''}{' '}
            Manuell bestätigte Werte bleiben erhalten. Es wurde nichts archiviert.
          </Notice>
        ) : null}

        {drafts.size > 0 ? (
          <Notice tone="info">
            {drafts.size} nicht gespeicherte Änderung{drafts.size === 1 ? '' : 'en'}.
          </Notice>
        ) : null}
      </div>

      <div className="review-grid">
        {/* --------------------------------------------------- decision -- */}
        <section className="card card-accent">
          <div className="card-header">
            <div className="card-title">
              <IconCheck size={17} />
              <h2 style={{ margin: 0 }}>Bewertung und Freigabe</h2>
            </div>
          </div>

          <DecisionPanel decision={decision} rule={appliedRule} />

          {preview.isPending ? <LoadingRow label="Archivziel wird ermittelt …" /> : null}
          <ErrorBanner error={preview.error} />
          {preview.data ? <ArchiveTargetPanel preview={preview.data} /> : null}

          <div className="row" style={{ marginTop: '1rem', gap: '0.5rem' }}>
            {can('document:review') ? (
              <button
                type="button"
                className="ghost"
                disabled={busy || archived}
                data-testid="recheck-button"
                onClick={() => {
                  if (drafts.size > 0) setPending('recheck')
                  else recheck.mutate()
                }}
              >
                <IconRefresh size={14} />
                <span>{recheck.isPending ? 'Wird geprüft …' : 'Erneut prüfen'}</span>
              </button>
            ) : null}

            {can('document:archive') ? (
              <button
                type="button"
                className="primary"
                data-testid="release-button"
                // Disabled until the server's own verdict says every
                // precondition is met, and while a request is in flight - which
                // is what makes a double click harmless on top of the key.
                // Also while an earlier attempt has no known outcome: starting
                // an independent second release is exactly what must not happen
                // there.
                disabled={!offerRelease || busy || archived || uncertain}
                onClick={() => {
                  // A new business attempt - but only when the previous one is
                  // genuinely finished. `attempt.current` is null in that case
                  // and non-null while one is still unresolved.
                  setApproval(null)
                  setConfirmOpen(true)
                }}
              >
                <IconArchive size={15} />
                <span>Freigeben und archivieren</span>
              </button>
            ) : (
              <p className="small faint" data-testid="no-archive-permission">
                Ihre Rolle erlaubt keine Freigabe.
              </p>
            )}
          </div>

          {uncertain ? (
            <p className="small faint" data-testid="release-uncertain-hint">
              Ein Freigabeversuch ist noch offen. Solange sein Ausgang nicht
              feststeht, wird keine zweite Freigabe angeboten.
            </p>
          ) : !offerRelease && !archived && can('document:archive') ? (
            <p className="small faint" data-testid="release-disabled-hint">
              Die Freigabe wird erst angeboten, wenn der Server keine Blockade mehr
              meldet. Erneut prüfen, nachdem die offenen Punkte korrigiert wurden.
            </p>
          ) : null}

          {archiveRecord ? (
            <dl className="definition-list" style={{ marginTop: '1rem' }}>
              <dt>Archivstatus</dt>
              <dd>
                <StatusBadge status={archiveRecord.status} />
              </dd>
              {/* Deliberately no storage key. It is relative to the archive
                  root and therefore not an absolute path, but it still carries
                  the storage namespace, and the readable destination is shown
                  above where it is any use. Where inside the archive the bytes
                  ended up is the server's business. */}
              <dt>Archiviert am</dt>
              <dd>{formatDateTime(archiveRecord.archived_at)}</dd>
            </dl>
          ) : null}
        </section>

        {/* ---------------------------------------------------- document -- */}
        <section className="card">
          <div className="card-header">
            <div className="card-title">
              <IconFileText size={17} />
              <h2 style={{ margin: 0 }}>Dokument</h2>
            </div>
            <ConfidenceBadge value={analysis.confidence} />
          </div>

          <dl className="definition-list">
            <dt>Dateiname</dt>
            <dd>{attachment.name}</dd>
            <dt>Absender</dt>
            <dd>{detail.data.message_sender ?? 'Nicht bekannt'}</dd>
            <dt>Eingang</dt>
            <dd>{formatDateTime(detail.data.message_received_at)}</dd>
            <dt>Größe</dt>
            <dd>{formatBytes(attachment.size)}</dd>
            <dt>Erkannter Dateityp</dt>
            <dd>
              {attachment.detected_content_type ?? 'Nicht geprüft'}
              {attachment.type_mismatch ? (
                <span className="badge badge-warn" style={{ marginLeft: '0.5rem' }}>
                  Weicht von der Angabe ab
                </span>
              ) : null}
            </dd>
            <dt>Dokumenttyp</dt>
            <dd>{documentTypeLabel(analysis.document_type)}</dd>
            <dt>Grundlage</dt>
            <dd>{classificationMethodLabel(analysis.classification_method)}</dd>
            <dt>Textauswertung</dt>
            <dd>{extractionStatusLabel(analysis.extraction_status)}</dd>
            <dt>Analysiert am</dt>
            <dd>{formatDateTime(analysis.analysed_at)}</dd>
          </dl>

          {analysis.error_message ? (
            <Notice tone="error">{analysis.error_message}</Notice>
          ) : null}

          {analysis.classification_signals.length > 0 ? (
            <details className="reasoning">
              <summary>Begründung der Einstufung</summary>
              {/* A pair per row - the signal and the weight it contributed - so
                  this list, and only this one, is laid out edge to edge. */}
              <ul className="reason-list is-split">
                {analysis.classification_signals.map((signal, index) => (
                  <li key={`${signal.signal}-${index}`}>
                    <span>{signal.detail}</span>
                    <span className="mono faint small">
                      {signal.weight > 0 ? `+${signal.weight.toFixed(2)}` : '—'}
                    </span>
                  </li>
                ))}
              </ul>
            </details>
          ) : null}
        </section>

        {/* ----------------------------------------------------- invoice -- */}
        <section className="card">
          <div className="card-header">
            <div className="card-title">
              <h2 style={{ margin: 0 }}>Rechnungsdaten</h2>
            </div>
            {invoice?.validation_issues.length ? (
              <span className="badge badge-warn">
                {invoice.validation_issues.length} Hinweis
                {invoice.validation_issues.length === 1 ? '' : 'e'}
              </span>
            ) : null}
          </div>

          {invoice ? (
            <>
              {invoice.validation_issues.length > 0 ? (
                <ul className="issue-list" data-testid="validation-issues">
                  {invoice.validation_issues.map((issue) => (
                    <li key={`${issue.code}-${issue.field ?? ''}`}>
                      <IconAlert size={13} />
                      <span>{issue.message}</span>
                    </li>
                  ))}
                </ul>
              ) : null}

              <form
                data-testid="invoice-form"
                onSubmit={(event) => {
                  event.preventDefault()
                  if (drafts.size === 0) return
                  correct.mutate(
                    [...drafts.entries()].map(([field_key, value]) => ({
                      field_key,
                      // An empty box is a deliberate clearing, which the API
                      // models as null - not as "no change".
                      value: value.trim() === '' ? null : value.trim(),
                    })),
                  )
                }}
              >
                <div className="table-wrap">
                  <table className="field-table">
                    <thead>
                      <tr>
                        <th scope="col">Feld</th>
                        <th scope="col">Wert</th>
                        <th scope="col">Herkunft</th>
                        <th scope="col" className="sr-only-head">
                          Aktion
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {INVOICE_FIELDS.map((key) => {
                        const field = fieldsByKey.get(key)
                        const value = field?.effective_value ?? null
                        const isEditing = editing.has(key)
                        const draft = drafts.get(key)
                        const corrected =
                          field?.manual_value !== null && field?.manual_value !== undefined
                        return (
                          <tr key={key} data-testid={`field-${key}`}>
                            <th scope="row">
                              {invoiceFieldLabel(key)}
                              {corrected ? (
                                <span
                                  className="badge badge-ok badge-inline"
                                  data-testid={`corrected-${key}`}
                                >
                                  Korrigiert
                                </span>
                              ) : null}
                            </th>
                            <td>
                              {isEditing ? (
                                <input
                                  aria-label={invoiceFieldLabel(key)}
                                  value={draft ?? value ?? ''}
                                  disabled={busy}
                                  data-dirty={draft !== undefined ? 'true' : undefined}
                                  onChange={(event) => {
                                    const next = event.target.value
                                    setDrafts((previous) => {
                                      const map = new Map(previous)
                                      if (next === (value ?? '')) map.delete(key)
                                      else map.set(key, next)
                                      return map
                                    })
                                  }}
                                />
                              ) : value === null ? (
                                <span className="faint">Nicht erkannt</span>
                              ) : MONEY_FIELDS.has(key) ? (
                                <span className="mono">
                                  {formatMoney(value, invoice.currency)}
                                </span>
                              ) : (
                                <span>{value}</span>
                              )}
                              {corrected && field?.normalized_value ? (
                                <div className="small faint">
                                  {/* Same formatting as the value above it -
                                      the two are meant to be compared, and
                                      "1.200,00 EUR" against "5000.00" reads
                                      like a different unit rather than a
                                      different number. */}
                                  Ursprünglich erkannt:{' '}
                                  {MONEY_FIELDS.has(key)
                                    ? formatMoney(field.normalized_value, invoice.currency)
                                    : field.normalized_value}
                                </div>
                              ) : null}
                            </td>
                            <td className="small">
                              {field ? (
                                <div className="stack" style={{ gap: '0.15rem' }}>
                                  <span>{fieldSourceLabel(field.source)}</span>
                                  {field.evidence ? (
                                    <span
                                      className="faint truncate"
                                      title={field.evidence}
                                      style={{ maxWidth: 260 }}
                                    >
                                      {field.evidence}
                                    </span>
                                  ) : null}
                                </div>
                              ) : (
                                <span className="faint">—</span>
                              )}
                            </td>
                            <td>
                              {!editable ? null : isEditing ? (
                                <span className="row" style={{ gap: '0.25rem' }}>
                                  {/* Submits every pending correction in one
                                      request - the API takes a list, and two
                                      round trips would advance the version
                                      twice for one act of reviewing. */}
                                  <button type="submit" className="small" disabled={busy}>
                                    <IconCheck size={13} />
                                    <span>Speichern</span>
                                  </button>
                                  <button
                                    type="button"
                                    className="small ghost"
                                    disabled={busy}
                                    onClick={() => {
                                      setEditing((previous) => {
                                        const next = new Set(previous)
                                        next.delete(key)
                                        return next
                                      })
                                      setDrafts((previous) => {
                                        const next = new Map(previous)
                                        next.delete(key)
                                        return next
                                      })
                                    }}
                                  >
                                    <IconX size={13} />
                                    <span className="visually-hidden">
                                      {invoiceFieldLabel(key)} nicht korrigieren
                                    </span>
                                  </button>
                                </span>
                              ) : (
                                <button
                                  type="button"
                                  className="small ghost"
                                  disabled={busy}
                                  onClick={() =>
                                    setEditing((previous) => new Set(previous).add(key))
                                  }
                                >
                                  Korrigieren
                                </button>
                              )}
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>

                {!editable ? (
                  archived ? (
                    <p className="small faint" data-testid="corrections-locked">
                      Archivierte Dokumente können nicht mehr korrigiert werden.
                    </p>
                  ) : (
                    <p className="small faint">Ihre Rolle erlaubt keine Korrekturen.</p>
                  )
                ) : drafts.size > 1 ? (
                  <div className="row" style={{ marginTop: '0.75rem', gap: '0.5rem' }}>
                    <button type="submit" disabled={busy} data-testid="save-corrections">
                      <IconCheck size={14} />
                      <span>
                        {correct.isPending
                          ? 'Wird gespeichert …'
                          : `Alle ${drafts.size} Korrekturen speichern`}
                      </span>
                    </button>
                  </div>
                ) : null}
              </form>
            </>
          ) : (
            <>
              <p className="muted">
                Für dieses Dokument wurden keine Rechnungsdaten erkannt.
              </p>
              {/* The analysis carries the same issue list the invoice panel
                  would show. Without an invoice there is no panel to carry it,
                  and the warnings the queue counted would be invisible here. */}
              {analysis.warnings.length > 0 ? (
                <ul className="issue-list" data-testid="analysis-warnings">
                  {analysis.warnings.map((warning, index) => (
                    <li key={index}>
                      <IconAlert size={13} />
                      <span>{String(warning.message ?? 'Hinweis zur Erkennung.')}</span>
                    </li>
                  ))}
                </ul>
              ) : null}
            </>
          )}
        </section>

        {/* -------------------------------------------------- assignment -- */}
        <section className="card">
          <div className="card-header">
            <div className="card-title">
              <h2 style={{ margin: 0 }}>Kunde und Projekt</h2>
            </div>
            {assignment ? (
              <StatusBadge
                status={assignment.review_status}
                label={reviewStatusLabel(assignment.review_status)}
              />
            ) : null}
          </div>

          {assignment ? (
            <AssignmentPanel
              key={`${assignment.confirmed_customer_id ?? ''}:${assignment.confirmed_project_id ?? ''}`}
              assignment={assignment}
              canReadCustomers={can('customer:read')}
              canReadProjects={can('project:read')}
              editable={editable}
              busy={busy}
              onDecide={(payload) => decide.mutate(payload)}
            />
          ) : (
            <p className="muted">Es liegt kein Zuordnungsvorschlag vor.</p>
          )}
        </section>
      </div>

      {confirmOpen ? (
        <ReleaseDialog
          detail={detail.data}
          busy={release.isPending}
          uncertain={uncertain}
          checking={detail.isFetching}
          onCancel={() => setConfirmOpen(false)}
          onCheckStatus={() => void detail.refetch()}
          onConfirm={() => {
            // Synchronous, so a second click in the same tick sends nothing.
            if (releaseInFlight.current) return
            releaseInFlight.current = true
            release.mutate()
          }}
        />
      ) : null}

      {pending ? (
        <ModalDialog
          title="Es gibt noch ungespeicherte Änderungen"
          testId="unsaved-dialog"
          onClose={() => setPending(null)}
          footer={
            <>
              <button
                type="button"
                className="ghost"
                data-testid="unsaved-cancel"
                onClick={() => setPending(null)}
              >
                Zurück zum Formular
              </button>
              <button
                type="button"
                className="primary"
                data-testid="unsaved-discard"
                onClick={() => {
                  const next = pending
                  setDrafts(new Map())
                  setEditing(new Set())
                  setPending(null)
                  if (next === 'recheck') recheck.mutate()
                  else navigate(backToQueue)
                }}
              >
                {pending === 'recheck'
                  ? 'Verwerfen und erneut prüfen'
                  : 'Verwerfen und zurückgehen'}
              </button>
            </>
          }
        >
          <p>
            {drafts.size} Korrektur{drafts.size === 1 ? '' : 'en'} {drafts.size === 1 ? 'ist' : 'sind'}{' '}
            noch nicht gespeichert.
          </p>
          <p className="muted small">
            {pending === 'recheck'
              ? 'Die erneute Prüfung bewertet den Stand auf dem Server - nicht das, was hier im Formular steht. Speichern Sie zuerst, wenn die Korrekturen einfließen sollen.'
              : 'Beim Verlassen der Seite gehen diese Eingaben verloren.'}
          </p>
        </ModalDialog>
      ) : null}

      {conflict ? (
        <ConflictDialog
          conflict={conflict}
          currentVersion={lockVersion}
          onClose={() => setConflict(null)}
        />
      ) : null}
    </PageShell>
  )
}

/* -------------------------------------------------------------------------- */

/**
 * The answer to "what am I looking at", above everything else.
 *
 * The same facts exist further down in their own panels, but a reviewer opening
 * a document should not have to assemble the picture from four places: what it
 * is, where it stands, who it belongs to, which rule touched it and whether it
 * is already filed. Every value comes from the response; nothing here is
 * derived, and an absent value says so rather than being left blank.
 */
function DocumentSummary({
  detail,
  rule,
  blockingCount,
}: {
  detail: DocumentDetail
  rule: RuleSummary | null
  blockingCount: number
}): JSX.Element {
  const { analysis, attachment, assignment, archive, decision } = detail
  const customer = assignment?.confirmed_customer_name ?? assignment?.proposed_customer_name
  const project = assignment?.confirmed_project_name ?? assignment?.proposed_project_name

  return (
    <section className="panel document-summary" aria-label="Überblick" data-testid="document-summary">
      <dl className="summary-grid">
        <div>
          <dt>Entscheidung</dt>
          <dd>
            {decision ? (
              <span
                className={`badge ${blockingCount > 0 ? 'badge-danger' : 'badge-gold'}`}
                data-status={decision.state}
                data-testid="summary-decision"
              >
                {decisionStateLabel(decision.state)}
              </span>
            ) : (
              <span className="faint">Nicht bewertet</span>
            )}
          </dd>
        </div>
        <div>
          <dt>Blockaden</dt>
          <dd data-testid="summary-blocking">
            {blockingCount === 0
              ? 'Keine'
              : `${blockingCount} offene${blockingCount === 1 ? 'r Punkt' : ' Punkte'}`}
          </dd>
        </div>
        <div>
          <dt>Verarbeitung</dt>
          <dd>
            <StatusBadge
              status={attachment.processing_status}
              label={processingStatusLabel(attachment.processing_status)}
            />
          </dd>
        </div>
        <div>
          <dt>Archiv</dt>
          <dd data-testid="summary-archive">
            {archive ? (
              <StatusBadge status={archive.status} />
            ) : (
              <span className="faint">Nicht archiviert</span>
            )}
          </dd>
        </div>
        <div>
          <dt>Dokumenttyp</dt>
          <dd>{documentTypeLabel(analysis.document_type)}</dd>
        </div>
        <div>
          <dt>Eingang</dt>
          <dd>{formatDateTime(detail.message_received_at)}</dd>
        </div>
        <div>
          <dt>Absender</dt>
          <dd className="truncate" title={detail.message_sender ?? undefined}>
            {detail.message_sender ?? <span className="faint">Nicht bekannt</span>}
          </dd>
        </div>
        <div>
          <dt>Kunde</dt>
          <dd data-testid="summary-customer">
            {customer ?? <span className="faint">Nicht zugeordnet</span>}
          </dd>
        </div>
        <div>
          <dt>Projekt</dt>
          <dd data-testid="summary-project">
            {project ?? <span className="faint">Nicht zugeordnet</span>}
          </dd>
        </div>
        <div>
          <dt>Regel</dt>
          <dd data-testid="summary-rule">
            {decision?.applied_rule_id ? (
              <>
                {/* A rule that cannot be resolved keeps a neutral name - never
                    an invented one. */}
                {rule?.name ?? 'Regel angewendet'}
                <span className="small faint" style={{ marginLeft: '0.4rem' }}>
                  Version {decision.applied_rule_version ?? '—'}
                </span>
              </>
            ) : (
              <span className="faint">Keine Regel angewendet</span>
            )}
          </dd>
        </div>
      </dl>
    </section>
  )
}

/**
 * The document cannot be shown - and that is all anybody is told.
 *
 * A document of another company answers 404 exactly like one that never
 * existed, and this screen keeps that promise: one neutral sentence, no id, no
 * code, no hint that the id might be real somewhere. The only difference it
 * draws is between "not available" and "something went wrong on the way", so a
 * reviewer knows whether retrying is worth anything.
 */
function DocumentUnavailable({
  error,
  backTo,
  onRetry,
}: {
  error: unknown
  backTo: string
  onRetry: () => void
}): JSX.Element {
  const missing = error instanceof ApiError && (error.status === 404 || error.status === 403)

  return (
    <PageShell title="Dokument" description="Dokumentprüfung">
      <section className="panel" data-testid="document-unavailable">
        <h2>{missing ? 'Dokument nicht verfügbar' : 'Das Dokument konnte nicht geladen werden'}</h2>
        <p className="muted">
          {missing
            ? 'Dieses Dokument existiert nicht oder gehört nicht zu Ihrem Arbeitsbereich.'
            : 'Der Abruf ist fehlgeschlagen. Bitte versuchen Sie es erneut.'}
        </p>
        <div className="row" style={{ gap: '0.5rem', marginTop: '1rem' }}>
          <Link className="button-like" to={backTo}>
            Zurück zur Dokumentprüfung
          </Link>
          {missing ? null : (
            <button type="button" className="ghost" data-testid="retry-document" onClick={onRetry}>
              <IconRefresh size={14} />
              <span>Erneut laden</span>
            </button>
          )}
        </div>
      </section>
    </PageShell>
  )
}

/**
 * Where the document would be filed, as the server describes it.
 *
 * Four business facts - customer, project, category, year - and no path. The
 * server no longer sends a key, segments or a namespace, so there is nothing
 * here to hide and nothing to reassemble: a browser that cannot see the
 * archive's layout cannot misreport it either.
 *
 * A missing assignment says so in words. The path fallbacks the storage layer
 * uses for that case - `ohne-kunde`, `ohne-projekt` - are how a *directory* is
 * named when nobody was assigned; they are not a statement about a document,
 * and they never reach a reader.
 */
function ArchiveTargetPanel({ preview }: { preview: ArchivePreview }): JSX.Element {
  return (
    <div className="archive-target">
      <h3 className="small caps">Archivziel</h3>
      <dl className="definition-list" data-testid="archive-target">
        <dt>Kunde</dt>
        <dd data-testid="target-customer">
          {preview.customer_name ?? <span className="faint">Kein Kunde zugeordnet</span>}
        </dd>
        <dt>Projekt</dt>
        <dd data-testid="target-project">
          {preview.project_name ?? <span className="faint">Kein Projekt zugeordnet</span>}
        </dd>
        <dt>Ablage</dt>
        <dd data-testid="target-category">{preview.category}</dd>
        <dt>Zeitraum</dt>
        <dd data-testid="target-period">
          {preview.period ?? <span className="faint">Kein Datum erkannt</span>}
        </dd>
      </dl>
      <p className="small faint">
        {preview.storage_backend === 'local' ? 'Lokales Archiv' : preview.storage_backend}
      </p>

      {preview.collision_expected ? (
        <Notice tone="info">
          An dieser Stelle liegt bereits eine Datei. Die vorhandene Datei wird nicht
          überschrieben; die Kopie erhält einen abweichenden Namen.
        </Notice>
      ) : null}

      {preview.duplicate_detected ? (
        <Notice tone="info">
          Ein inhaltlich identischer Anhang wurde bereits verarbeitet.
        </Notice>
      ) : null}

      {preview.warnings.length > 0 ? (
        <ul className="issue-list" data-testid="archive-warnings">
          {preview.warnings.map((warning, index) => (
            <li key={index}>
              <IconAlert size={13} />
              <span>{warning}</span>
            </li>
          ))}
        </ul>
      ) : null}

      {/* The preview's own `blocking_reasons` are deliberately not rendered as
          blockers. They answer the two-step archive question - "is a confirmed
          assignment already on record" - which the one-step release settles by
          confirming it. Showing them beside an enabled release button would
          contradict it. The decision panel above is the single answer to "why
          can I not release this". */}
    </div>
  )
}

function ApprovalResult({
  result,
  replayed,
}: {
  result: ApproveDocumentResponse
  /** The answer arrived after the outcome had been unknown. */
  replayed: boolean
}): JSX.Element {
  if (result.status === 'archived') {
    return (
      <Notice tone="ok">
        {replayed ? (
          <>
            <strong>Der offene Freigabeversuch war bereits abgeschlossen.</strong>{' '}
            Das Dokument ist archiviert. Es wurde keine zweite Ablage erzeugt.
          </>
        ) : (
          <>
            {/* Deliberately no storage key: the reviewer released a document,
                and where the bytes landed inside the archive is the server's
                business. The readable destination is shown above, before the
                decision, which is where it is any use. */}
            <strong>Dokument freigegeben und archiviert.</strong> Die Ablage ist
            unter dem oben angezeigten Archivziel erfolgt.
          </>
        )}
      </Notice>
    )
  }
  if (result.status === 'already_archived') {
    return (
      <Notice tone="info">
        <strong>Dieses Dokument war bereits archiviert.</strong> Es wurde kein
        zweites Mal abgelegt.
      </Notice>
    )
  }
  return (
    <Notice tone="error">
      <strong>Die Freigabe ist nicht erfolgt: {approvalStatusLabel(result.status)}.</strong>{' '}
      {result.code ? errorMessage(result.code, '') : null}
      {result.blocking_reasons.length > 0 ? (
        <ul className="reason-list">
          {result.blocking_reasons.map((reason, index) => (
            <li key={index}>{reason}</li>
          ))}
        </ul>
      ) : null}
    </Notice>
  )
}

function ReleaseDialog({
  detail,
  busy,
  uncertain,
  checking,
  onCancel,
  onCheckStatus,
  onConfirm,
}: {
  detail: DocumentDetail
  busy: boolean
  /** An earlier send of this attempt got no answer. */
  uncertain: boolean
  /** A status check is currently running. */
  checking: boolean
  onCancel: () => void
  onCheckStatus: () => void
  onConfirm: () => void
}): JSX.Element {
  const { assignment, invoice, analysis, decision } = detail
  return (
    <ModalDialog
      title={
        uncertain
          ? 'Ausgang der Freigabe noch offen'
          : 'Dokument freigeben und archivieren?'
      }
      testId="release-dialog"
      // While the outcome is unknown the dialog does not close itself either:
      // there is no "cancel" for something that may already have happened, and
      // dismissing it would leave the reviewer with the normal release button
      // and no idea that an attempt is still open.
      busy={busy || uncertain}
      onClose={onCancel}
      footer={
        uncertain ? (
          <>
            <button
              type="button"
              className="ghost"
              onClick={onCheckStatus}
              disabled={busy || checking}
              data-testid="release-check-status"
            >
              <IconRefresh size={14} />
              <span>{checking ? 'Wird geprüft …' : 'Status prüfen'}</span>
            </button>
            {/* The same affordance as below, and deliberately the same test
                id: it sends *this* attempt, which is what the button always
                did. Only its wording changes, because the reviewer needs to
                know they are repeating rather than starting something. */}
            <button
              type="button"
              className="primary"
              onClick={onConfirm}
              disabled={busy || checking}
              data-testid="release-confirm"
            >
              {busy ? 'Wird wiederholt …' : 'Denselben Versuch wiederholen'}
            </button>
          </>
        ) : (
          <>
            <button type="button" className="ghost" onClick={onCancel} disabled={busy}>
              Abbrechen
            </button>
            <button
              type="button"
              className="primary"
              onClick={onConfirm}
              disabled={busy}
              data-testid="release-confirm"
            >
              {busy ? 'Wird freigegeben …' : 'Jetzt freigeben'}
            </button>
          </>
        )
      }
    >
      {uncertain ? (
        <div className="alert alert-warn" role="status" data-testid="release-uncertain">
          <p>
            Die Antwort konnte nicht sicher empfangen werden. Es steht nicht fest,
            ob die Freigabe bereits abgeschlossen wurde.
          </p>
          <p className="muted small">
            Starten Sie keinen neuen Freigabeversuch. Prüfen Sie zuerst den Status.
            Eine Wiederholung sendet denselben Vorgang erneut - sie kann das
            Dokument kein zweites Mal ablegen.
          </p>
        </div>
      ) : null}

      <p className="muted small">
        Das Dokument wird als Kopie im Archiv abgelegt. Die E-Mail in Microsoft 365
        bleibt unverändert; das Original bleibt zusätzlich erhalten.
      </p>
      <p className="muted small">
        Alle Prüfungen laufen unmittelbar vor der Ablage noch einmal auf dem Server.
        Hat sich seither etwas geändert, wird die Freigabe abgelehnt statt ausgeführt.
      </p>
      <dl className="definition-list">
        <dt>Kunde</dt>
        <dd>{assignment?.confirmed_customer_name ?? assignment?.proposed_customer_name ?? '—'}</dd>
        <dt>Projekt</dt>
        <dd>{assignment?.confirmed_project_name ?? assignment?.proposed_project_name ?? '—'}</dd>
        <dt>Dokumenttyp</dt>
        <dd>{documentTypeLabel(analysis.document_type)}</dd>
        <dt>Rechnungsnummer</dt>
        <dd className="mono">{invoice?.invoice_number ?? 'Nicht erkannt'}</dd>
        <dt>Betrag</dt>
        <dd className="mono">{formatMoney(invoice?.gross_amount ?? null, invoice?.currency)}</dd>
        <dt>Ablage</dt>
        <dd>Lokales Archiv, abgelegt unter Kunde und Projekt</dd>
        <dt>Bearbeitungsstand</dt>
        <dd className="mono small">Version {decision?.lock_version ?? '—'}</dd>
      </dl>

      {decision && decision.warnings.length > 0 ? (
        <div className="alert alert-warn" role="status" data-testid="release-warnings">
          <strong>Hinweise:</strong>
          <ul className="reason-list">
            {decision.warnings.map((warning, index) => (
              <li key={index}>{warning}</li>
            ))}
          </ul>
        </div>
      ) : null}
    </ModalDialog>
  )
}

function ConflictDialog({
  conflict,
  currentVersion,
  onClose,
}: {
  conflict: NonNullable<Conflict>
  currentVersion: number | null
  onClose: () => void
}): JSX.Element {
  const archivedCase = conflict.kind === 'archived'
  return (
    <ModalDialog
      title={archivedCase ? 'Dokument bereits archiviert' : 'Das Dokument wurde inzwischen geändert'}
      testId="conflict-dialog"
      onClose={onClose}
      footer={
        <button type="button" className="primary" onClick={onClose} data-testid="conflict-close">
          Aktuellen Stand ansehen
        </button>
      }
    >
      {archivedCase ? (
        <>
          <p>
            Dieses Dokument wurde bereits archiviert. Es kann nicht mehr geändert
            und nicht erneut freigegeben werden.
          </p>
          <p className="muted small">
            Ihre Aktion „{conflict.action}“ wurde nicht ausgeführt. Am Archiv hat
            sich dadurch nichts geändert.
          </p>
        </>
      ) : (
        <>
          <p>
            Jemand anderes hat dieses Dokument geändert, während Sie daran
            gearbeitet haben. Ihre Aktion „{conflict.action}“ wurde deshalb{' '}
            <strong>nicht übernommen</strong> - der neuere Stand bleibt unangetastet.
          </p>
          <dl className="definition-list">
            <dt>Stand beim Absenden</dt>
            <dd className="mono small">
              Version {conflict.serverVersion !== null && currentVersion !== null
                ? Math.max(1, Math.min(conflict.serverVersion - 1, currentVersion))
                : '—'}
            </dd>
            <dt>Aktueller Stand</dt>
            <dd className="mono small" data-testid="conflict-current-version">
              Version {conflict.serverVersion ?? currentVersion ?? '—'}
            </dd>
          </dl>
          <p className="muted small">
            Der aktuelle Stand wurde bereits neu geladen. Ihre noch nicht
            übernommenen Eingaben stehen weiterhin im Formular - bitte prüfen Sie
            sie gegen den neuen Stand und speichern Sie erneut. Es wird nichts
            automatisch wiederholt.
          </p>
        </>
      )}
    </ModalDialog>
  )
}

function AssignmentPanel({
  assignment,
  canReadCustomers,
  canReadProjects,
  editable,
  busy,
  onDecide,
}: {
  assignment: NonNullable<DocumentDetail['assignment']>
  canReadCustomers: boolean
  canReadProjects: boolean
  editable: boolean
  busy: boolean
  onDecide: (payload: {
    decision: ReviewStatus
    customer_id?: string | null
    project_id?: string | null
    note?: string | null
  }) => void
}): JSX.Element {
  const [customerId, setCustomerId] = useState(
    assignment.confirmed_customer_id ?? assignment.proposed_customer_id ?? '',
  )
  const [projectId, setProjectId] = useState(
    assignment.confirmed_project_id ?? assignment.proposed_project_id ?? '',
  )
  const [note, setNote] = useState('')

  const changed =
    customerId !== (assignment.proposed_customer_id ?? '')
    || projectId !== (assignment.proposed_project_id ?? '')

  return (
    <>
      <div className="row" style={{ gap: '1rem', marginBottom: '0.75rem' }}>
        <span className="stack" style={{ gap: '0.2rem' }}>
          <span className="small faint">Kunde</span>
          <ConfidenceBadge value={assignment.customer_confidence} />
        </span>
        <span className="stack" style={{ gap: '0.2rem' }}>
          <span className="small faint">Projekt</span>
          <ConfidenceBadge value={assignment.project_confidence} />
        </span>
      </div>

      {assignment.conflicts.length > 0 ? (
        <ul className="issue-list" data-testid="assignment-conflicts">
          {assignment.conflicts.map((conflict, index) => (
            <li key={index}>
              <IconAlert size={13} />
              <span>{String(conflict.message ?? 'Mehrdeutige Zuordnung.')}</span>
            </li>
          ))}
        </ul>
      ) : null}

      {assignment.reasons.length > 0 ? (
        <ul className="reason-list" data-testid="assignment-reasons">
          {assignment.reasons.map((reason, index) => (
            <li key={index}>
              <span>{reason}</span>
            </li>
          ))}
        </ul>
      ) : null}

      <dl className="definition-list" style={{ marginTop: '1rem' }}>
        <dt>Bestätigter Kunde</dt>
        <dd data-testid="confirmed-customer">
          {assignment.confirmed_customer_name ?? <span className="faint">Nicht bestätigt</span>}
        </dd>
        <dt>Bestätigtes Projekt</dt>
        <dd data-testid="confirmed-project">
          {assignment.confirmed_project_name ?? <span className="faint">Nicht bestätigt</span>}
        </dd>
        {assignment.decided_at ? (
          <>
            <dt>Entschieden am</dt>
            <dd>{formatDateTime(assignment.decided_at)}</dd>
          </>
        ) : null}
        {assignment.decision_note ? (
          <>
            <dt>Notiz</dt>
            <dd>{assignment.decision_note}</dd>
          </>
        ) : null}
      </dl>

      {editable ? (
        <div className="stack" style={{ marginTop: '1rem' }}>
          {/* Both lists come from the server, narrowed there. Only this
              tenant's own records are reachable at all - the isolation is the
              server's, and nothing here re-implements it. */}
          <AssignmentPicker
            label="Kunde"
            testId="customer-picker"
            path="/customers"
            numberKey="customer_number"
            extraQuery={{ status: 'active' }}
            value={customerId}
            currentName={
              assignment.confirmed_customer_name ?? assignment.proposed_customer_name
            }
            emptyLabel="Kein Kunde ausgewählt"
            disabled={busy}
            enabled={canReadCustomers}
            onChange={(id) => {
              setCustomerId(id)
              // A project of the previous customer must not survive the change.
              setProjectId('')
            }}
          />

          <AssignmentPicker
            label="Projekt"
            testId="project-picker"
            path="/projects"
            numberKey="project_number"
            // The customer relation is the server's to apply, not the browser's.
            extraQuery={{ status: 'active', customer_id: customerId || undefined }}
            value={projectId}
            currentName={
              assignment.confirmed_project_name ?? assignment.proposed_project_name
            }
            emptyLabel="Kein Projekt ausgewählt"
            disabled={busy}
            enabled={canReadProjects}
            onChange={setProjectId}
          />

          <label>
            <span>Notiz (optional)</span>
            <input
              value={note}
              maxLength={1000}
              disabled={busy}
              onChange={(event) => setNote(event.target.value)}
            />
          </label>

          <div className="row">
            <button
              type="button"
              disabled={busy}
              data-testid="save-assignment"
              onClick={() =>
                onDecide({
                  decision: changed ? 'corrected' : 'confirmed',
                  customer_id: customerId || null,
                  project_id: projectId || null,
                  note: note || null,
                })
              }
            >
              <IconCheck size={14} />
              <span>{changed ? 'Korrektur bestätigen' : 'Zuordnung bestätigen'}</span>
            </button>
            <button
              type="button"
              className="ghost"
              disabled={busy}
              onClick={() => onDecide({ decision: 'rejected', note: note || null })}
            >
              <IconX size={14} />
              <span>Ablehnen</span>
            </button>
          </div>
        </div>
      ) : null}
    </>
  )
}
