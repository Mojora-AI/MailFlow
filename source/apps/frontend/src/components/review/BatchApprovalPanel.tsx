/**
 * Sammelfreigabe: a concrete selection, previewed, then explicitly executed.
 *
 * The two halves are kept apart on purpose, and the separation is the feature:
 *
 * * **The preview writes nothing.** It answers "what would happen", per
 *   document, and says so in as many words. A reviewer may look at it and walk
 *   away, and nothing has been archived.
 * * **The execution re-checks everything.** The preview is not an input to it -
 *   the server re-evaluates every gate for every document immediately before
 *   writing. The confirmation dialog says that plainly rather than implying the
 *   preview was a promise.
 *
 * The versions sent to the execution are the ones the preview reported. That is
 * deliberate: a document somebody changed in between must come back as `stale`
 * and stay in the review, instead of being released on the strength of a page
 * that no longer describes it.
 *
 * One business attempt uses one idempotency key. A retry after a lost
 * connection re-sends the same key and gets the same answer; only a genuinely
 * new attempt mints a new one.
 */

import { useEffect, useRef, useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { Link } from 'react-router-dom'

import { ApiError, api } from '@/api/client'
import type {
  BatchApprovalResponse,
  DocumentApprovalResult,
  ReviewQueueItem,
} from '@/api/types'
import { IconAlert, IconArchive, IconCheck, IconX } from '@/components/icons'
import { ModalDialog } from '@/components/review/ModalDialog'
import { ErrorBanner, Notice } from '@/components/ui'
import { approvalStatusLabel, errorMessage } from '@/lib/labels'
import {
  MAX_BATCH_SELECTION,
  approvalTone,
  batchSummaryRows,
  newIdempotencyKey,
} from '@/lib/review'

export function BatchApprovalPanel({
  selected,
  open,
  atLimit,
  onOpenChange,
  onClear,
  onFinished,
}: {
  selected: Map<string, ReviewQueueItem>
  open: boolean
  atLimit: boolean
  onOpenChange: (open: boolean) => void
  onClear: () => void
  onFinished: () => void
}): JSX.Element | null {
  const [preview, setPreview] = useState<BatchApprovalResponse | null>(null)
  const [result, setResult] = useState<BatchApprovalResponse | null>(null)
  const [confirming, setConfirming] = useState(false)
  /** The result arrived after the outcome had been unknown. */
  const [replayed, setReplayed] = useState(false)
  /**
   * The names of the documents the answer is about, captured when the preview
   * was taken. The selection is cleared after a run - deliberately, so nobody
   * presses the button twice - and the result must not turn into a list of
   * anonymous ids the moment it does.
   */
  const [names, setNames] = useState<Map<string, string>>(new Map())
  /**
   * The attempt that is running or has not been resolved yet.
   *
   * The key and the items are frozen *together*. The server's idempotency
   * fingerprint is a hash of every document id and every version the request
   * named, so a retry assembled from a newer preview is not the same attempt -
   * it is a recycled key, and the server refuses it. Re-taking a preview of the
   * same selection is enough to change those versions, which is why the payload
   * cannot be rebuilt at send time.
   */
  const attempt = useRef<{
    key: string
    items: { analysis_id: string; expected_lock_version: number | null }[]
  } | null>(null)
  /**
   * The server never answered, so nobody knows what this run did.
   *
   * Not an error: a batch that lost its response may have archived every
   * document, none, or some. The only safe moves are to ask what the state is
   * and to repeat the *same* attempt.
   */
  const [uncertain, setUncertain] = useState(false)
  /**
   * A send is on its way right now.
   *
   * `isPending` is state, and between the click that starts the mutation and
   * the render that disables the button there is a gap a real double click
   * fits into. The receipt would deduplicate the second request, but a request
   * only the receipt table stops is still a request.
   */
  const inFlight = useRef(false)
  /** The selection the current preview describes. */
  const previewFor = useRef<string | null>(null)

  const ids = [...selected.keys()]
  const fingerprint = ids.join(',')

  // A changed selection invalidates the preview *and* the key: the answer
  // described a different set of documents, and re-using the key for a new set
  // is exactly what the backend refuses as `idempotency_key_reused`.
  //
  // The *result* deliberately survives. Clearing the selection is what happens
  // after a successful run, and a reviewer who then loses the per-document
  // outcome has no way to find out which document was refused and why.
  useEffect(() => {
    if (previewFor.current !== null && previewFor.current !== fingerprint) {
      setPreview(null)
      previewFor.current = null
      // Only a finished attempt may be forgotten. While one is unresolved the
      // selection is frozen too (see the controls below), so this cannot drop
      // a key that a retry still needs.
      if (!uncertain) attempt.current = null
    }
  }, [fingerprint, uncertain])

  const previewMutation = useMutation({
    mutationFn: () =>
      api.post<BatchApprovalResponse>('/documents/batch-approval/preview', {
        analysis_ids: ids,
      }),
    onSuccess: (response) => {
      setPreview(response)
      previewFor.current = fingerprint
      setNames(new Map([...selected].map(([id, item]) => [id, item.attachment_name])))
      setResult(null)
      // A status check during an unresolved run: if every document is filed,
      // the run is answered - by the state rather than by the response.
      if (uncertain && response.items.every((item) => item.status === 'already_archived')) {
        attempt.current = null
        setUncertain(false)
        setResult(response)
        setReplayed(true)
        onFinished()
      }
    },
  })

  const executeMutation = useMutation({
    mutationFn: () => {
      // One attempt, one key, one payload - see the comment on `attempt`.
      const current = attempt.current ?? {
        key: newIdempotencyKey('batch'),
        items: (preview?.items ?? [])
          .filter((item) => item.status !== 'not_found')
          .map((item) => ({
            analysis_id: item.analysis_id,
            expected_lock_version: item.lock_version,
          })),
      }
      attempt.current = current
      return api.post<BatchApprovalResponse>(
        '/documents/batch-approval',
        { items: current.items, confirmed: true },
        { headers: { 'Idempotency-Key': current.key } },
      )
    },
    onSuccess: (response) => {
      // Only now, and only from the server's own counts. An answer that arrives
      // after an unknown outcome is this run being reported again, not a second
      // one, so it is announced as such.
      setResult(response)
      setReplayed(uncertain)
      attempt.current = null
      setUncertain(false)
      setConfirming(false)
      onFinished()
    },
    onError: (error) => {
      // A domain refusal is an answer: the server says it wrote nothing for
      // this request. Silence - no response, or a 5xx that may equally have
      // come from a proxy after some documents were already filed - is not.
      if (!(error instanceof ApiError) || error.status >= 500) {
        setUncertain(true)
        // The dialog has to go. Its backdrop covers the panel, and the panel is
        // where the only two safe moves live - asking what the state is, and
        // repeating this attempt. Leaving it open would show a reviewer a
        // question they cannot answer.
        setConfirming(false)
        return
      }
      attempt.current = null
      setUncertain(false)
    },
    onSettled: () => {
      inFlight.current = false
    },
  })

  if (selected.size === 0 && !result) return null

  const eligible = preview?.eligible ?? 0
  const blocked = (preview?.blocked ?? 0) + (preview?.not_found ?? 0)

  return (
    <section className="panel batch-panel" aria-label="Sammelfreigabe" data-testid="batch-panel">
      <div className="batch-panel-head">
        <div className="stack" style={{ gap: '0.2rem' }}>
          <strong data-testid="batch-count">
            {selected.size} von höchstens {MAX_BATCH_SELECTION} Dokumenten ausgewählt
          </strong>
          <span className="small faint">
            Nur ausdrücklich ausgewählte Dokumente werden übergeben.
          </span>
        </div>

        <div className="row" style={{ gap: '0.5rem' }}>
          <button
            type="button"
            className="ghost small"
            // While a run's outcome is unknown, a fresh preview would change
            // the versions the pending attempt has to quote.
            disabled={selected.size === 0 || previewMutation.isPending || uncertain}
            data-testid="batch-preview"
            onClick={() => {
              onOpenChange(true)
              previewMutation.mutate()
            }}
          >
            {previewMutation.isPending ? 'Vorschau wird geprüft …' : 'Vorschau anzeigen'}
          </button>
          <button
            type="button"
            className="ghost small"
            disabled={selected.size === 0 || uncertain}
            data-testid="batch-clear"
            onClick={() => {
              onClear()
              onOpenChange(false)
            }}
          >
            <IconX size={13} />
            <span>Auswahl aufheben</span>
          </button>
        </div>
      </div>

      {atLimit ? (
        <Notice tone="info">
          Die Auswahl hat das Maximum von {MAX_BATCH_SELECTION} Dokumenten erreicht.
          Weitere Dokumente können erst nach einer Freigabe ausgewählt werden.
        </Notice>
      ) : null}

      {/* An unknown outcome is explained below in the reviewer's words. The
          generic banner would put the transport message beside it and read as
          a settled failure, which is the one thing nobody knows. */}
      <ErrorBanner
        error={previewMutation.error ?? (uncertain ? null : executeMutation.error)}
      />

      {uncertain ? (
        <div className="alert alert-warn" role="status" data-testid="batch-uncertain">
          <p>
            <strong>Der Ausgang dieser Sammelfreigabe steht nicht fest.</strong> Die
            Antwort konnte nicht sicher empfangen werden. Es ist möglich, dass ein
            Teil der Dokumente bereits archiviert wurde.
          </p>
          <p className="muted small">
            Starten Sie keine neue Sammelfreigabe. Prüfen Sie zuerst den Stand.
            Eine Wiederholung sendet denselben Vorgang erneut; bereits abgelegte
            Dokumente werden dabei nicht ein zweites Mal archiviert.
          </p>
          <div className="row" style={{ gap: '0.5rem', marginTop: '0.75rem' }}>
            <button
              type="button"
              className="ghost small"
              disabled={previewMutation.isPending || executeMutation.isPending}
              data-testid="batch-check-status"
              onClick={() => previewMutation.mutate()}
            >
              {previewMutation.isPending ? 'Stand wird geprüft …' : 'Stand prüfen'}
            </button>
            <button
              type="button"
              className="primary small"
              disabled={previewMutation.isPending || executeMutation.isPending}
              data-testid="batch-retry"
              onClick={() => {
                if (inFlight.current) return
                inFlight.current = true
                executeMutation.mutate()
              }}
            >
              {executeMutation.isPending
                ? 'Wird wiederholt …'
                : 'Denselben Vorgang wiederholen'}
            </button>
          </div>
        </div>
      ) : null}

      {open && preview ? (
        <div className="batch-preview" data-testid="batch-preview-result">
          <Notice tone="info">
            Die Vorschau hat nichts archiviert. Jedes Dokument wird bei der
            Ausführung erneut serverseitig geprüft.
          </Notice>

          <dl className="batch-counts">
            <div>
              <dt>Ausgewählt</dt>
              <dd data-testid="preview-selected">{preview.selected}</dd>
            </div>
            <div>
              <dt>Zugänglich</dt>
              <dd data-testid="preview-found">{preview.found}</dd>
            </div>
            <div>
              <dt>Geeignet</dt>
              <dd data-testid="preview-eligible">{preview.eligible}</dd>
            </div>
            <div>
              <dt>Blockiert</dt>
              <dd data-testid="preview-blocked">{preview.blocked}</dd>
            </div>
            <div>
              <dt>Bereits archiviert</dt>
              <dd data-testid="preview-already">{preview.already_archived}</dd>
            </div>
            <div>
              <dt>Nicht verfügbar</dt>
              <dd data-testid="preview-not-found">{preview.not_found}</dd>
            </div>
          </dl>

          <ResultTable items={preview.items} names={names} caption="Vorschau je Dokument" />

          <div className="row" style={{ justifyContent: 'flex-end', marginTop: '1rem' }}>
            <button
              type="button"
              className="primary"
              disabled={eligible === 0 || executeMutation.isPending}
              data-testid="batch-execute"
              onClick={() => setConfirming(true)}
            >
              <IconArchive size={15} />
              <span>Freigabe ausführen</span>
            </button>
          </div>
          {eligible === 0 ? (
            <p className="small faint" style={{ textAlign: 'right' }}>
              Kein ausgewähltes Dokument ist derzeit freigabefähig.
            </p>
          ) : null}
        </div>
      ) : null}

      {result ? (
        <div className="batch-result" data-testid="batch-result">
          <Notice tone={result.failed > 0 ? 'error' : 'ok'}>
            <strong>
              {result.archived} von {result.selected} Dokumenten wurden archiviert.
            </strong>{' '}
            {replayed
              ? 'Das ist das Ergebnis des offenen Vorgangs, nicht eines zweiten '
                + 'Laufs. Es wurde nichts doppelt abgelegt. '
              : null}
            Blockierte und veraltete Dokumente bleiben in der Prüfung.
          </Notice>

          <dl className="batch-counts">
            {batchSummaryRows(result).map((row) => (
              <div key={row.key}>
                <dt>{row.label}</dt>
                <dd data-testid={`result-${row.key}`}>{row.value}</dd>
              </div>
            ))}
          </dl>

          <ResultTable items={result.items} names={names} caption="Ergebnis je Dokument" />

          {result.correlation_id ? (
            <p className="small mono faint">Referenz: {result.correlation_id}</p>
          ) : null}
        </div>
      ) : null}

      {confirming && preview ? (
        <ModalDialog
          title="Sammelfreigabe ausführen?"
          testId="batch-confirm-dialog"
          busy={executeMutation.isPending}
          onClose={() => setConfirming(false)}
          footer={
            <>
              <button
                type="button"
                className="ghost"
                disabled={executeMutation.isPending}
                onClick={() => setConfirming(false)}
              >
                Abbrechen
              </button>
              <button
                type="button"
                className="primary"
                disabled={executeMutation.isPending}
                data-testid="batch-confirm"
                onClick={() => {
                  // Synchronous, so a second click in the same tick sends
                  // nothing at all.
                  if (inFlight.current) return
                  inFlight.current = true
                  executeMutation.mutate()
                }}
              >
                {executeMutation.isPending
                  ? 'Wird ausgeführt …'
                  : `${eligible} Dokument${eligible === 1 ? '' : 'e'} freigeben`}
              </button>
            </>
          }
        >
          <p className="muted small">
            {eligible} Dokument{eligible === 1 ? ' ist' : 'e sind'} nach der Vorschau
            freigabefähig, {blocked} nicht.
          </p>
          <p className="muted small">
            Die Vorschau ist keine Zusage: jedes Dokument wird unmittelbar vor der
            Ablage erneut geprüft. Ein Dokument, das sich seither geändert hat,
            wird nicht archiviert, sondern als veraltet gemeldet.
          </p>
          <p className="muted small">
            Die Dokumente werden als Kopie im Archiv abgelegt. Die E-Mails in
            Microsoft 365 bleiben unverändert.
          </p>
        </ModalDialog>
      ) : null}
    </section>
  )
}

/* -------------------------------------------------------------------------- */

/** One row per document, in the preview and in the result - the same shape. */
function ResultTable({
  items,
  names,
  caption,
}: {
  items: DocumentApprovalResult[]
  names: Map<string, string>
  caption: string
}): JSX.Element {
  return (
    <div className="table-wrap">
      <table className="field-table" data-testid="batch-items">
        <caption className="visually-hidden">{caption}</caption>
        <thead>
          <tr>
            <th scope="col">Dokument</th>
            <th scope="col">Ergebnis</th>
            <th scope="col">Begründung</th>
            <th scope="col">Regel</th>
            <th scope="col">Version</th>
          </tr>
        </thead>
        <tbody>
          {items.map((item) => {
            const tone = approvalTone(item.status)
            return (
              <tr key={item.analysis_id} data-testid={`batch-item-${item.analysis_id}`}>
                <th scope="row">
                  {/* A document the caller may not see has no link: the id is
                      reported, and nothing implies it exists somewhere. */}
                  {item.status === 'not_found' ? (
                    <span className="faint">Nicht verfügbar</span>
                  ) : (
                    <Link to={`/documents/${item.analysis_id}`}>
                      {names.get(item.analysis_id) ?? 'Dokument'}
                    </Link>
                  )}
                </th>
                <td>
                  <span
                    className={`badge badge-${
                      tone === 'ok' ? 'ok' : tone === 'warn' ? 'warn' : tone === 'info' ? 'info' : 'danger'
                    }`}
                    data-status={item.status}
                  >
                    {approvalStatusLabel(item.status)}
                  </span>
                </td>
                <td className="small">
                  {item.blocking_reasons.length > 0 ? (
                    <ul className="reason-list">
                      {item.blocking_reasons.map((reason, index) => (
                        <li key={index}>
                          <IconAlert size={12} />
                          <span>{reason}</span>
                        </li>
                      ))}
                    </ul>
                  ) : item.code ? (
                    <span>{errorMessage(item.code, '')}</span>
                  ) : item.status === 'archived' ? (
                    <span className="faint">
                      <IconCheck size={12} /> Abgelegt
                    </span>
                  ) : (
                    <span className="faint">—</span>
                  )}
                  {item.warnings.length > 0 ? (
                    <div className="small faint">
                      {item.warnings.length} Hinweis{item.warnings.length === 1 ? '' : 'e'}
                    </div>
                  ) : null}
                </td>
                <td className="small">
                  {item.applied_rule_id ? 'Regel angewendet' : <span className="faint">—</span>}
                </td>
                <td className="small mono cell-numeric">{item.lock_version ?? '—'}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
