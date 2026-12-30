/**
 * Attachments of one imported message, with their workflow state.
 *
 * Two actions live here and both are explicit:
 *
 * * **Anhänge laden** asks Microsoft for the attachment metadata. The mail
 *   import does not expand attachments, so a message imported earlier has none
 *   recorded - this closes that gap on request rather than at every import.
 * * **Verarbeiten** fetches the bytes and runs the analysis. It is the moment a
 *   file is first opened, so it is a button, never a side effect.
 */

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'

import { api, getAccessToken } from '@/api/client'
import type { DocumentAttachment, DocumentDetail } from '@/api/types'
import { useAuth } from '@/auth/context'
import {
  IconDownload,
  IconPaperclip,
  IconRefresh,
  IconSearch,
} from '@/components/icons'
import { ErrorBanner, LoadingRow, StatusBadge } from '@/components/ui'
import { formatBytes, processingStatusLabel, storageStatusLabel } from '@/lib/labels'

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? '/api/v1'

function DownloadButton({ attachment }: { attachment: DocumentAttachment }): JSX.Element {
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  /**
   * `fetch` rather than a plain link, so the bearer token travels with the
   * request and the response status can be checked. The object URL is revoked
   * straight after the click.
   */
  async function download(): Promise<void> {
    setError(null)
    setBusy(true)
    try {
      const response = await fetch(
        `${API_BASE}/document-attachments/${attachment.id}/content`,
        {
          credentials: 'include',
          headers: { Authorization: `Bearer ${getAccessToken() ?? ''}` },
        },
      )
      if (!response.ok) {
        setError('Der Anhang konnte nicht geladen werden.')
        return
      }
      const blob = await response.blob()
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = attachment.safe_name
      document.body.appendChild(link)
      link.click()
      link.remove()
      URL.revokeObjectURL(url)
    } catch {
      setError('Der Anhang konnte nicht geladen werden.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <button type="button" className="small" disabled={busy} onClick={() => void download()}>
        <IconDownload size={13} />
        <span>Original</span>
      </button>
      {error ? (
        <span className="cell-sub" style={{ color: 'var(--danger)' }}>
          {error}
        </span>
      ) : null}
    </>
  )
}

export function MessageAttachments({
  messageId,
  hasAttachments,
}: {
  messageId: string
  hasAttachments: boolean
}): JSX.Element {
  const { can } = useAuth()
  const queryClient = useQueryClient()
  const [processingId, setProcessingId] = useState<string | null>(null)

  const attachments = useQuery({
    queryKey: ['message-attachments', messageId],
    queryFn: () =>
      api.get<DocumentAttachment[]>(`/messages/${messageId}/document-attachments`),
    enabled: Boolean(messageId) && can('attachment:read'),
  })

  function refresh(): void {
    void queryClient.invalidateQueries({ queryKey: ['message-attachments', messageId] })
    void queryClient.invalidateQueries({ queryKey: ['documents'] })
  }

  const discover = useMutation({
    mutationFn: () =>
      api.post<DocumentAttachment[]>(
        `/messages/${messageId}/document-attachments/discover`,
        {},
      ),
    onSuccess: refresh,
  })

  const process = useMutation({
    mutationFn: (attachmentId: string) =>
      api.post<DocumentDetail>(`/document-attachments/${attachmentId}/process`, {}),
    onSettled: () => {
      setProcessingId(null)
      refresh()
    },
  })

  const items = attachments.data ?? []
  const canProcess = can('document:process')

  return (
    <section className="card">
      <div className="card-header">
        <div className="card-title">
          <IconPaperclip size={16} />
          <h2 style={{ margin: 0 }}>Anhänge</h2>
        </div>
        <span className="row" style={{ gap: '0.5rem' }}>
          <span className="small faint">{items.length}</span>
          {canProcess && hasAttachments ? (
            <button
              type="button"
              className="ghost small"
              disabled={discover.isPending}
              onClick={() => discover.mutate()}
              data-testid="discover-attachments"
            >
              <IconSearch size={13} />
              <span>{discover.isPending ? 'Wird geladen …' : 'Anhänge laden'}</span>
            </button>
          ) : null}
        </span>
      </div>

      <ErrorBanner error={attachments.error ?? discover.error ?? process.error} />
      {attachments.isPending ? <LoadingRow /> : null}

      {!attachments.isPending && items.length === 0 ? (
        <p className="muted small">
          {hasAttachments
            ? 'Für diese E-Mail sind noch keine Anhänge erfasst. Über „Anhänge laden“ werden '
              + 'die Metadaten aus Microsoft 365 nachgeladen.'
            : 'Keine Anhänge.'}
        </p>
      ) : null}

      {items.length > 0 ? (
        <div className="table-wrap">
          <table data-testid="attachment-table">
            <thead>
              <tr>
                <th scope="col">Name</th>
                <th scope="col">Typ</th>
                <th scope="col">Größe</th>
                <th scope="col">Ablage</th>
                <th scope="col">Verarbeitung</th>
                <th scope="col" className="sr-only-head">
                  Aktionen
                </th>
              </tr>
            </thead>
            <tbody>
              {items.map((attachment) => (
                <tr key={attachment.id} data-testid={`attachment-${attachment.id}`}>
                  <td className="cell-primary">
                    <span className="row" style={{ gap: '0.4rem' }}>
                      <IconPaperclip size={13} />
                      <span className="mono">{attachment.safe_name}</span>
                    </span>
                    {attachment.safe_name !== attachment.name ? (
                      <span className="cell-sub" title="Originalname aus der E-Mail">
                        Original: {attachment.name}
                      </span>
                    ) : null}
                    {attachment.type_mismatch ? (
                      <span className="cell-sub warn-inline">
                        Tatsächlicher Dateityp weicht ab
                      </span>
                    ) : null}
                  </td>
                  <td className="small">
                    {attachment.detected_content_type ?? attachment.content_type ?? '—'}
                  </td>
                  <td className="cell-numeric small">{formatBytes(attachment.size)}</td>
                  <td>
                    <StatusBadge
                      status={attachment.storage_status}
                      label={storageStatusLabel(attachment.storage_status)}
                    />
                  </td>
                  <td>
                    <StatusBadge
                      status={attachment.processing_status}
                      label={processingStatusLabel(attachment.processing_status)}
                    />
                    {attachment.processing_error_message ? (
                      <span className="cell-sub" style={{ color: 'var(--danger)' }}>
                        {attachment.processing_error_message}
                      </span>
                    ) : null}
                  </td>
                  <td>
                    <span className="row" style={{ gap: '0.35rem' }}>
                      {attachment.analysis_id ? (
                        <Link
                          className="button-like small"
                          to={`/documents/${attachment.analysis_id}`}
                        >
                          Prüfen
                        </Link>
                      ) : null}
                      {canProcess ? (
                        <button
                          type="button"
                          className="small ghost"
                          disabled={process.isPending}
                          onClick={() => {
                            setProcessingId(attachment.id)
                            process.mutate(attachment.id)
                          }}
                          data-testid={`process-${attachment.id}`}
                        >
                          <IconRefresh size={13} />
                          <span>
                            {process.isPending && processingId === attachment.id
                              ? 'Wird verarbeitet …'
                              : attachment.analysis_id
                                ? 'Erneut prüfen'
                                : 'Anhang verarbeiten'}
                          </span>
                        </button>
                      ) : null}
                      {attachment.downloadable && can('attachment:download') ? (
                        <DownloadButton attachment={attachment} />
                      ) : null}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}

      <p className="small faint" style={{ marginTop: '0.85rem' }}>
        Anhänge werden in einer internen Quarantäneablage gespeichert, niemals ausgeführt
        und nicht automatisch entpackt. Die E-Mail in Microsoft 365 bleibt unverändert.
      </p>
    </section>
  )
}
