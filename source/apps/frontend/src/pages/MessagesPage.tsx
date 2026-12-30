import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'

import { api, buildQuery } from '@/api/client'
import type { Mailbox, MessageListItem, Page } from '@/api/types'
import { useAuth } from '@/auth/context'
import { IconMail, IconPaperclip } from '@/components/icons'
import {
  DataPagination,
  EmptyState,
  ErrorBanner,
  KpiBadge,
  PageShell,
  Panel,
  StatusBadge,
  TableSkeleton,
} from '@/components/ui'
import { formatDateTime } from '@/lib/format'
import { statusLabel } from '@/lib/labels'

/** Matches the approved screen. All four options are within the API's limit of 200. */
const PAGE_SIZE_OPTIONS = [10, 20, 50, 100]
const DEFAULT_PAGE_SIZE = 20

export function MessagesPage(): JSX.Element {
  const { activeTenant } = useAuth()
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE)
  const [mailboxId, setMailboxId] = useState('')
  const [sender, setSender] = useState('')
  const [since, setSince] = useState('')
  const tableRef = useRef<HTMLDivElement>(null)

  const mailboxes = useQuery({
    queryKey: ['mailboxes', activeTenant?.tenant_id],
    queryFn: () => api.get<Page<Mailbox>>('/mailboxes?page_size=100'),
  })

  const query = useQuery({
    queryKey: ['messages', activeTenant?.tenant_id, page, pageSize, mailboxId, sender, since],
    queryFn: () =>
      api.get<Page<MessageListItem>>(
        `/messages${buildQuery({
          page,
          page_size: pageSize,
          mailbox_id: mailboxId,
          sender,
          // The date input yields `YYYY-MM-DD`; the API wants an instant.
          since: since ? `${since}T00:00:00Z` : '',
        })}`,
      ),
  })

  const mailboxName = (id: string): string =>
    mailboxes.data?.items.find((m) => m.id === id)?.address ?? '—'

  function resetPage<T>(setter: (value: T) => void) {
    return (value: T) => {
      setter(value)
      setPage(1)
    }
  }

  return (
    <PageShell
      title="E-Mails"
      description="Importierte E-Mails des aktiven Unternehmens. MailFlow liest ausschließlich; es wird nichts verändert."
      actions={
        query.data ? (
          <KpiBadge
            value={query.data.total}
            label="Einträge"
            singular="Eintrag"
            icon={<IconMail size={22} />}
          />
        ) : null
      }
    >
      {/* Only the three filters the list endpoint actually supports. A status or
          "unread" chip would look right and return nothing. */}
      <Panel>
        <div className="toolbar">
          <label>
            <span>Postfach</span>
            <select
              value={mailboxId}
              onChange={(event) => resetPage(setMailboxId)(event.target.value)}
            >
              <option value="">Alle Postfächer</option>
              {mailboxes.data?.items.map((mailbox) => (
                <option key={mailbox.id} value={mailbox.id}>
                  {mailbox.address}
                </option>
              ))}
            </select>
          </label>
          <label>
            <span>Absender</span>
            <input
              type="search"
              value={sender}
              placeholder="Teil der Adresse"
              onChange={(event) => resetPage(setSender)(event.target.value)}
            />
          </label>
          <label>
            <span>Empfangen ab</span>
            <input
              type="date"
              value={since}
              onChange={(event) => resetPage(setSince)(event.target.value)}
            />
          </label>
        </div>
      </Panel>

      <ErrorBanner error={query.error} />
      {query.isPending ? <TableSkeleton /> : null}

      {query.data ? (
        query.data.items.length === 0 ? (
          <EmptyState
            title="Keine E-Mails vorhanden"
            detail="Sobald ein Postfach verbunden und ein Import gestartet wurde, erscheinen die E-Mails hier."
          />
        ) : (
          <>
            <div className="table-wrap is-scrollable" ref={tableRef}>
              <table>
                <thead>
                  <tr>
                    <th style={{ width: '26%' }}>Absender</th>
                    <th>Betreff</th>
                    <th style={{ width: '15%' }}>Postfach</th>
                    <th style={{ width: '9%' }}>Anhänge</th>
                    <th style={{ width: '14%' }}>Empfangen</th>
                    <th style={{ width: '11%' }}>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {query.data.items.map((message) => (
                    <tr key={message.id} data-testid="message-row">
                      <td className="cell-primary">
                        {message.sender_name ?? message.sender_address ?? '—'}
                        {message.sender_name ? (
                          <span className="cell-sub">{message.sender_address ?? '—'}</span>
                        ) : null}
                      </td>
                      <td className="cell-primary">
                        <Link to={`/messages/${message.id}`}>
                          {message.subject || '(ohne Betreff)'}
                        </Link>
                      </td>
                      <td className="small faint">{mailboxName(message.mailbox_id)}</td>
                      <td className="cell-numeric">
                        {message.has_attachments ? (
                          <span className="row" style={{ gap: '0.3rem' }}>
                            <IconPaperclip size={13} />
                            {message.attachment_count}
                          </span>
                        ) : (
                          <span className="faint">—</span>
                        )}
                      </td>
                      <td className="cell-numeric small">
                        {formatDateTime(message.received_at)}
                      </td>
                      <td>
                        <StatusBadge
                          status={message.import_status}
                          label={statusLabel(message.import_status)}
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <DataPagination
              page={query.data.page}
              pageSize={query.data.page_size}
              total={query.data.total}
              pageSizeOptions={PAGE_SIZE_OPTIONS}
              busy={query.isFetching}
              scrollTargetRef={tableRef}
              onPageChange={setPage}
              onPageSizeChange={(next) => {
                // Page 1, always: page 7 of a 20-per-page result is nowhere in
                // a 100-per-page one.
                setPageSize(next)
                setPage(1)
              }}
            />
          </>
        )
      ) : null}
    </PageShell>
  )
}
