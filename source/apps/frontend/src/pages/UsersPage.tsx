import { useRef, useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, buildQuery } from '@/api/client'
import type { Membership, Page, Role } from '@/api/types'
import { useAuth } from '@/auth/context'
import { IconUserPlus, IconUsers } from '@/components/icons'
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
import { roleLabel } from '@/lib/labels'

const ASSIGNABLE_ROLES: Role[] = ['tenant_admin', 'reviewer', 'member', 'auditor']
/** Same options and default as the mail list, which is the reference. */
const PAGE_SIZE_OPTIONS = [10, 20, 50, 100]
const DEFAULT_PAGE_SIZE = 20

export function UsersPage(): JSX.Element {
  const { can, activeTenant } = useAuth()
  const queryClient = useQueryClient()
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE)
  const tableRef = useRef<HTMLDivElement>(null)
  const [email, setEmail] = useState('')
  const [displayName, setDisplayName] = useState('')
  const [role, setRole] = useState<Role>('member')
  const [formError, setFormError] = useState<unknown>(null)

  const query = useQuery({
    queryKey: ['memberships', activeTenant?.tenant_id, page, pageSize],
    queryFn: () =>
      api.get<Page<Membership>>(`/memberships${buildQuery({ page, page_size: pageSize })}`),
  })

  const create = useMutation({
    mutationFn: (payload: { email: string; display_name?: string; role: Role }) =>
      api.post<Membership>('/memberships', payload),
    onSuccess: async () => {
      setEmail('')
      setDisplayName('')
      setFormError(null)
      await queryClient.invalidateQueries({ queryKey: ['memberships'] })
    },
    onError: (error) => setFormError(error),
  })

  const changeRole = useMutation({
    mutationFn: ({ id, nextRole }: { id: string; nextRole: Role }) =>
      api.patch<Membership>(`/memberships/${id}`, { role: nextRole }),
    onSuccess: async () => {
      setFormError(null)
      await queryClient.invalidateQueries({ queryKey: ['memberships'] })
    },
    onError: (error) => setFormError(error),
  })

  function handleCreate(event: FormEvent): void {
    event.preventDefault()
    create.mutate({ email, role, ...(displayName ? { display_name: displayName } : {}) })
  }

  return (
    <PageShell
      title="Benutzer und Rollen"
      description="Mitgliedschaften im aktiven Unternehmen. Die Rolle platform_admin kann hier bewusst nicht vergeben werden."
      actions={
        query.data ? (
          <KpiBadge
            value={query.data.total}
            label="Mitglieder"
            singular="Mitglied"
            icon={<IconUsers size={22} />}
          />
        ) : null
      }
    >
      {can('membership:manage') ? (
        <Panel
          form
          title="Mitgliedschaft hinzufügen"
          icon={<IconUserPlus size={20} />}
          note={
            'Ein neu eingeladenes Konto hat noch kein Passwort und kann sich erst anmelden, '
            + 'wenn eine Anmeldemöglichkeit bereitgestellt wurde. Einladungs-E-Mails sind in '
            + 'dieser Phase nicht Teil des Funktionsumfangs.'
          }
        >
          <form onSubmit={handleCreate}>
            <ErrorBanner error={formError} />
            <div className="toolbar">
              <label>
                <span>E-Mail</span>
                <input
                  type="email"
                  required
                  value={email}
                  placeholder="name@unternehmen.invalid"
                  onChange={(event) => setEmail(event.target.value)}
                />
              </label>
              <label>
                <span>Anzeigename</span>
                <input
                  value={displayName}
                  placeholder="Vor- und Nachname"
                  onChange={(event) => setDisplayName(event.target.value)}
                />
              </label>
              <label>
                <span>Rolle</span>
                <select value={role} onChange={(event) => setRole(event.target.value as Role)}>
                  {ASSIGNABLE_ROLES.map((option) => (
                    <option key={option} value={option}>
                      {roleLabel(option)}
                    </option>
                  ))}
                </select>
              </label>
              <button type="submit" className="primary" disabled={create.isPending}>
                <IconUserPlus size={15} />
                Hinzufügen
              </button>
            </div>
          </form>
        </Panel>
      ) : null}

      <ErrorBanner error={query.error} />
      {query.isPending ? <TableSkeleton /> : null}

      {query.data ? (
        query.data.items.length === 0 ? (
          <EmptyState title="Keine Mitgliedschaften" />
        ) : (
          <>
            <div className="table-wrap" ref={tableRef}>
              <table>
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>E-Mail</th>
                    <th>Rolle</th>
                    <th>Mitgliedschaft</th>
                    <th>Letzte Anmeldung</th>
                  </tr>
                </thead>
                <tbody>
                  {query.data.items.map((membership) => (
                    <tr key={membership.id}>
                      <td className="cell-primary">{membership.user.display_name}</td>
                      <td className="small">{membership.user.email}</td>
                      <td>
                        {/* A dark select, not a coloured chip: the role is
                            editable here, and an editable value has to look
                            editable. */}
                        {can('membership:manage') ? (
                          <select
                            className="select-compact"
                            aria-label={`Rolle von ${membership.user.display_name}`}
                            value={membership.role}
                            disabled={changeRole.isPending}
                            onChange={(event) =>
                              changeRole.mutate({
                                id: membership.id,
                                nextRole: event.target.value as Role,
                              })
                            }
                          >
                            {ASSIGNABLE_ROLES.map((option) => (
                              <option key={option} value={option}>
                                {roleLabel(option)}
                              </option>
                            ))}
                          </select>
                        ) : (
                          roleLabel(membership.role)
                        )}
                      </td>
                      <td>
                        <StatusBadge status={membership.status} />
                      </td>
                      <td className="small faint cell-numeric">
                        {formatDateTime(membership.user.last_login_at)}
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
