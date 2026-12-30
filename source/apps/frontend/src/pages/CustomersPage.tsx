import { useRef, useState, type FormEvent } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, buildQuery } from '@/api/client'
import type { Customer, Page } from '@/api/types'
import { useAuth } from '@/auth/context'
import { IconBuilding, IconPlus, IconUserPlus } from '@/components/icons'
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
import { formatDateTime } from '@/lib/format'

/** Same options and default as the mail list, which is the reference. */
const PAGE_SIZE_OPTIONS = [10, 20, 50, 100]
const DEFAULT_PAGE_SIZE = 20

export function CustomersPage(): JSX.Element {
  const { can, activeTenant } = useAuth()
  const queryClient = useQueryClient()
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE)
  const tableRef = useRef<HTMLDivElement>(null)
  // The URL owns the search term rather than component state: a global search
  // hit navigates to `/customers?search=…`, and that has to arrive filtered
  // even when the page is already mounted.
  const [searchParams, setSearchParams] = useSearchParams()
  const search = searchParams.get('search') ?? ''
  const [name, setName] = useState('')
  const [customerNumber, setCustomerNumber] = useState('')
  const [formError, setFormError] = useState<unknown>(null)

  const listKey = ['customers', activeTenant?.tenant_id, page, pageSize, search]
  const query = useQuery({
    queryKey: listKey,
    queryFn: () =>
      api.get<Page<Customer>>(
        `/customers${buildQuery({ page, page_size: pageSize, search })}`,
      ),
  })

  const create = useMutation({
    mutationFn: (payload: { name: string; customer_number?: string }) =>
      api.post<Customer>('/customers', payload),
    onSuccess: async () => {
      setName('')
      setCustomerNumber('')
      setFormError(null)
      await queryClient.invalidateQueries({ queryKey: ['customers'] })
    },
    onError: (error) => setFormError(error),
  })

  function handleCreate(event: FormEvent): void {
    event.preventDefault()
    create.mutate({
      name,
      ...(customerNumber ? { customer_number: customerNumber } : {}),
    })
  }

  return (
    <PageShell
      title="Kunden"
      description="Kunden des aktiven Unternehmens. Kundennummern sind je Unternehmen eindeutig."
      actions={
        query.data ? (
          <KpiBadge
            value={query.data.total}
            label="Kunden"
            singular="Kunde"
            icon={<IconBuilding size={22} />}
          />
        ) : null
      }
    >
      <div className="search-row">
        <SearchField
          label="Kunden durchsuchen"
          value={search}
          placeholder="Name oder Kundennummer suchen …"
          onChange={(value) => {
            // `replace` so typing does not fill the back button with keystrokes.
            setSearchParams(value ? { search: value } : {}, { replace: true })
            setPage(1)
          }}
        />
      </div>

      {can('customer:manage') ? (
        <Panel form title="Neuen Kunden anlegen" icon={<IconUserPlus size={20} />}>
          <form onSubmit={handleCreate}>
            <ErrorBanner error={formError} />
            <div className="toolbar">
              <label>
                <span>Name</span>
                <input
                  required
                  value={name}
                  placeholder="Kundenname"
                  onChange={(event) => setName(event.target.value)}
                />
              </label>
              <label>
                <span>Kundennummer</span>
                <input
                  value={customerNumber}
                  placeholder="Kundennummer"
                  onChange={(event) => setCustomerNumber(event.target.value)}
                />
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
          <EmptyState
            title="Noch keine Kunden erfasst"
            detail="Legen Sie einen Kunden an, um Projekte zuordnen zu können."
          />
        ) : (
          <>
            <div className="table-wrap" ref={tableRef}>
              <table>
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>Kundennummer</th>
                    <th>Bekannte Domains</th>
                    <th>Status</th>
                    <th>Angelegt</th>
                  </tr>
                </thead>
                <tbody>
                  {query.data.items.map((customer) => (
                    <tr key={customer.id}>
                      <td className="cell-primary">{customer.name}</td>
                      <td className="mono">{customer.customer_number ?? '—'}</td>
                      <td className="small">
                        {customer.known_email_domains.length > 0
                          ? customer.known_email_domains.join(', ')
                          : '—'}
                      </td>
                      <td>
                        <StatusBadge status={customer.status} />
                      </td>
                      <td className="small faint cell-numeric">
                        {formatDateTime(customer.created_at)}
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
