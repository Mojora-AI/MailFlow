import { useRef, useState, type FormEvent } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, buildQuery } from '@/api/client'
import type { Customer, Page, Project } from '@/api/types'
import { useAuth } from '@/auth/context'
import { IconBriefcase, IconPlus } from '@/components/icons'
import {
  DataPagination,
  EmptyState,
  ErrorBanner,
  KpiBadge,
  PageShell,
  Panel,
  SearchField,
  StatusBadge,
  TableSkeleton,
} from '@/components/ui'

/** Same options and default as the mail list, which is the reference. */
const PAGE_SIZE_OPTIONS = [10, 20, 50, 100]
const DEFAULT_PAGE_SIZE = 20

export function ProjectsPage(): JSX.Element {
  const { can, activeTenant } = useAuth()
  const queryClient = useQueryClient()
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE)
  const tableRef = useRef<HTMLDivElement>(null)
  // The URL owns the search term - see the note in CustomersPage.
  const [searchParams, setSearchParams] = useSearchParams()
  const search = searchParams.get('search') ?? ''
  const [name, setName] = useState('')
  const [projectNumber, setProjectNumber] = useState('')
  const [customerId, setCustomerId] = useState('')
  const [formError, setFormError] = useState<unknown>(null)

  const query = useQuery({
    queryKey: ['projects', activeTenant?.tenant_id, page, pageSize, search],
    queryFn: () =>
      api.get<Page<Project>>(`/projects${buildQuery({ page, page_size: pageSize, search })}`),
  })

  const customers = useQuery({
    queryKey: ['customers', 'all', activeTenant?.tenant_id],
    queryFn: () => api.get<Page<Customer>>('/customers?page_size=200'),
    enabled: can('customer:read'),
  })

  const create = useMutation({
    mutationFn: (payload: Record<string, string>) => api.post<Project>('/projects', payload),
    onSuccess: async () => {
      setName('')
      setProjectNumber('')
      setCustomerId('')
      setFormError(null)
      await queryClient.invalidateQueries({ queryKey: ['projects'] })
    },
    onError: (error) => setFormError(error),
  })

  function handleCreate(event: FormEvent): void {
    event.preventDefault()
    create.mutate({
      name,
      ...(projectNumber ? { project_number: projectNumber } : {}),
      ...(customerId ? { customer_id: customerId } : {}),
    })
  }

  const customerName = (id: string | null): string => {
    if (!id) return '—'
    return customers.data?.items.find((customer) => customer.id === id)?.name ?? '—'
  }

  return (
    <PageShell
      title="Projekte"
      description="Projekte des aktiven Unternehmens. Projektnummern sind je Unternehmen eindeutig."
      actions={
        query.data ? (
          <KpiBadge
            value={query.data.total}
            label="Projekte"
            singular="Projekt"
            icon={<IconBriefcase size={22} />}
          />
        ) : null
      }
    >
      <div className="search-row">
        <SearchField
          label="Projekte durchsuchen"
          value={search}
          placeholder="Name oder Projektnummer suchen …"
          onChange={(value) => {
            setSearchParams(value ? { search: value } : {}, { replace: true })
            setPage(1)
          }}
        />
      </div>

      {can('project:manage') ? (
        <Panel form title="Neues Projekt anlegen" icon={<IconBriefcase size={20} />}>
          <form onSubmit={handleCreate}>
            <ErrorBanner error={formError} />
            <div className="toolbar">
              <label>
                <span>Name</span>
                <input
                  required
                  value={name}
                  placeholder="Projektname"
                  onChange={(event) => setName(event.target.value)}
                />
              </label>
              <label>
                <span>Projektnummer</span>
                <input
                  value={projectNumber}
                  placeholder="Projektnummer"
                  onChange={(event) => setProjectNumber(event.target.value)}
                />
              </label>
              <label>
                <span>Kunde</span>
                <select
                  value={customerId}
                  onChange={(event) => setCustomerId(event.target.value)}
                >
                  <option value="">Ohne Kunden</option>
                  {customers.data?.items.map((customer) => (
                    <option key={customer.id} value={customer.id}>
                      {customer.name}
                    </option>
                  ))}
                </select>
              </label>
              <button type="submit" className="primary" disabled={create.isPending}>
                <IconPlus size={15} />
                Anlegen
              </button>
            </div>
          </form>
        </Panel>
      ) : null}

      <ErrorBanner error={query.error} />
      {query.isPending ? <TableSkeleton /> : null}

      {query.data ? (
        query.data.items.length === 0 ? (
          <EmptyState title="Noch keine Projekte erfasst" />
        ) : (
          <>
            <div className="table-wrap" ref={tableRef}>
              <table>
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>Projektnummer</th>
                    <th>Kunde</th>
                    <th>Status</th>
                    <th>Archivpfad-Hinweis</th>
                  </tr>
                </thead>
                <tbody>
                  {query.data.items.map((project) => (
                    <tr key={project.id}>
                      <td className="cell-primary">{project.name}</td>
                      <td className="mono">{project.project_number ?? '—'}</td>
                      <td>{customerName(project.customer_id)}</td>
                      <td>
                        <StatusBadge status={project.status} />
                      </td>
                      <td className="small mono">{project.archive_path_hint ?? '—'}</td>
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
