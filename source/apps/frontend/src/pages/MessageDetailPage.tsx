import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'

import { api } from '@/api/client'
import type { MessageDetail } from '@/api/types'
import { MessageAttachments } from '@/components/MessageAttachments'
import {
  ErrorBanner,
  LoadingRow,
  PageShell,
  Panel,
  StatusBadge,
} from '@/components/ui'
import { formatDateTime } from '@/lib/format'
import { statusLabel } from '@/lib/labels'

export function MessageDetailPage(): JSX.Element {
  const { messageId = '' } = useParams()
  const [view, setView] = useState<'text' | 'html'>('text')

  const query = useQuery({
    queryKey: ['message', messageId],
    queryFn: () => api.get<MessageDetail>(`/messages/${messageId}`),
    enabled: Boolean(messageId),
  })

  const message = query.data

  return (
    <PageShell
      title={message?.subject || 'E-Mail'}
      description="Importierte E-Mail. Es gibt bewusst keine Aktionen zum Antworten, Verschieben oder Löschen."
      actions={<Link to="/messages">Zurück zur Liste</Link>}
    >
      <ErrorBanner error={query.error} />
      {query.isPending ? <LoadingRow /> : null}

      {message ? (
        <>
          <Panel>
            <dl className="definition-list">
              <dt>Absender</dt>
              <dd>
                {message.sender_name ? `${message.sender_name} · ` : ''}
                <span className="mono">{message.sender_address ?? '—'}</span>
              </dd>
              <dt>Empfänger</dt>
              <dd className="small">
                {message.to_recipients.length > 0 ? message.to_recipients.join(', ') : '—'}
              </dd>
              <dt>CC</dt>
              <dd className="small">
                {message.cc_recipients.length > 0 ? message.cc_recipients.join(', ') : '—'}
              </dd>
              <dt>Empfangen</dt>
              <dd>{formatDateTime(message.received_at)}</dd>
              <dt>Wichtigkeit</dt>
              <dd className="small">{message.importance ?? 'normal'}</dd>
              <dt>Gelesen (importierter Zustand)</dt>
              <dd className="small">{message.is_read ? 'Ja' : 'Nein'}</dd>
              <dt>Importiert</dt>
              <dd className="row" style={{ gap: '0.5rem' }}>
                <span>{formatDateTime(message.imported_at)}</span>
                <StatusBadge
                  status={message.import_status}
                  label={statusLabel(message.import_status)}
                />
              </dd>
            </dl>

            {message.removed_at_source_at ? (
              <div className="alert alert-info" role="status" style={{ marginTop: '1rem' }}>
                Diese E-Mail wurde in Microsoft 365 entfernt. Die lokale Kopie bleibt zur
                Nachvollziehbarkeit erhalten (Stand:{' '}
                {formatDateTime(message.removed_at_source_at)}).
              </div>
            ) : null}
          </Panel>

          <Panel>
            <div className="view-switch" role="group" aria-label="Darstellung des Inhalts">
              <button
                type="button"
                aria-pressed={view === 'text'}
                onClick={() => setView('text')}
                data-testid="view-text"
              >
                Sichere Textansicht
              </button>
              {message.body_html ? (
                <button
                  type="button"
                  aria-pressed={view === 'html'}
                  onClick={() => setView('html')}
                  data-testid="view-html"
                >
                  Bereinigtes HTML
                </button>
              ) : null}
            </div>

            {message.blocked_remote_content > 0 ? (
              <div className="alert alert-info" role="status" data-testid="blocked-remote">
                {message.blocked_remote_content} externe Inhalte (z. B. Bilder oder
                Zählpixel) wurden entfernt und werden nicht nachgeladen.
              </div>
            ) : null}
            {message.body_truncated ? (
              <div className="alert alert-info" role="status">
                Der Inhalt wurde wegen seiner Größe gekürzt.
              </div>
            ) : null}

            <div className="body-view">
              {view === 'text' ? (
                <pre data-testid="body-text">
                  {message.body_text || '(kein Textinhalt)'}
                </pre>
              ) : (
                <div
                  className="mail-html"
                  data-testid="body-html"
                  // The backend sanitised this before storing it: scripts, frames,
                  // event handlers and remote references are already gone. This is
                  // the only place in the application that renders mail markup.
                  dangerouslySetInnerHTML={{ __html: message.body_html ?? '' }}
                />
              )}
            </div>
          </Panel>

          <MessageAttachments
            messageId={message.id}
            hasAttachments={message.has_attachments}
          />
        </>
      ) : null}
    </PageShell>
  )
}
