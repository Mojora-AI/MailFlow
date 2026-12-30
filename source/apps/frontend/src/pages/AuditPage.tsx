import { useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'

import { api, buildQuery } from '@/api/client'
import type { AuditEvent, Page } from '@/api/types'
import { useAuth } from '@/auth/context'
import { IconShield } from '@/components/icons'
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

/** Who caused the event. `actor_label` is what the backend records; the type is
 *  the fallback for anything the system did on its own. */
const ACTOR_TYPES: Record<string, string> = {
  user: 'Benutzer',
  system: 'System',
  integration: 'Integration',
}

/** Same options and default as the mail list, which is the reference. */
const PAGE_SIZE_OPTIONS = [10, 20, 50, 100]
const DEFAULT_PAGE_SIZE = 20

export function AuditPage(): JSX.Element {
  const { activeTenant } = useAuth()
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE)
  const tableRef = useRef<HTMLDivElement>(null)
  const [action, setAction] = useState('')

  const actions = useQuery({
    queryKey: ['audit-actions'],
    queryFn: () => api.get<string[]>('/audit-events/actions'),
  })

  const query = useQuery({
    queryKey: ['audit-events', activeTenant?.tenant_id, page, pageSize, action],
    queryFn: () =>
      api.get<Page<AuditEvent>>(
        `/audit-events${buildQuery({ page, page_size: pageSize, action })}`,
      ),
  })

  return (
    <PageShell
      title="Audit-Protokoll"
      description="Nachvollziehbare Ereignisse des aktiven Unternehmens. Inhalte von E-Mails, Passwörter und Tokens werden hier bewusst nicht gespeichert."
      actions={
        query.data ? (
          <KpiBadge
            value={query.data.total}
            label="Ereignisse"
            singular="Ereignis"
            icon={<IconShield size={22} />}
          />
        ) : null
      }
    >
      <Panel>
        <div className="toolbar">
          <label>
            <span>Aktion</span>
            <select
              value={action}
              onChange={(event) => {
                setAction(event.target.value)
                setPage(1)
              }}
            >
              <option value="">Alle Aktionen</option>
              {actions.data?.map((value) => (
                <option key={value} value={value}>
                  {value}
                </option>
              ))}
            </select>
          </label>
        </div>
      </Panel>

      <ErrorBanner error={query.error} />
      {query.isPending ? <TableSkeleton /> : null}

      {query.data ? (
        query.data.items.length === 0 ? (
          <EmptyState
            title="Keine Ereignisse gefunden"
            detail="Für den gewählten Filter liegen keine Einträge vor."
          />
        ) : (
          <>
            <div className="table-wrap" ref={tableRef}>
              <table>
                <thead>
                  <tr>
                    <th scope="col">Zeitpunkt</th>
                    <th scope="col">Benutzer</th>
                    <th scope="col">Aktion</th>
                    <th scope="col">Objekt</th>
                    <th scope="col">Resultat</th>
                    <th scope="col">Details</th>
                    <th scope="col">Referenz</th>
                  </tr>
                </thead>
                <tbody>
                  {query.data.items.map((event) => (
                    <tr key={event.id}>
                      <td className="small faint cell-numeric">
                        {formatDateTime(event.created_at)}
                      </td>
                      <td>
                        {/* The label when the backend recorded one, otherwise
                            the actor type - never a guessed name. */}
                        <span className="text-strong">
                          {event.actor_label ?? ACTOR_TYPES[event.actor_type] ?? '—'}
                        </span>
                        {event.actor_label ? (
                          <span className="cell-sub">
                            {ACTOR_TYPES[event.actor_type] ?? event.actor_type}
                          </span>
                        ) : null}
                      </td>
                      <td className="mono small">{event.action}</td>
                      <td className="small">
                        {event.resource_type ?? '—'}
                        {event.resource_id ? (
                          <span className="cell-sub mono">{event.resource_id}</span>
                        ) : null}
                      </td>
                      <td>
                        <StatusBadge status={event.outcome} />
                      </td>
                      <td className="mono small">
                        {Object.keys(event.metadata).length > 0
                          ? JSON.stringify(event.metadata)
                          : '—'}
                      </td>
                      <td className="mono small faint">{event.correlation_id ?? '—'}</td>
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
