import { useState } from 'react'

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { fireEvent, render, screen, waitFor } from '@testing-library/react'

import type { AppointmentSearchFilters } from '@application/services/PaymentsService'

import { usePendingDepositAppointments } from './usePayments'

const mockGet = jest.fn()

jest.mock('@infrastructure/http/client', () => ({
  __esModule: true,
  default: { get: (...args: unknown[]) => mockGet(...args) }
}))

interface DepositRow {
  public_id: string
  client_name: string
  starts_at: string
  ends_at: string
  status: string
  service_name: string
  service_id: string
  staff_name: string
  staff_id: string
  client_id: string
  price_amount: string
  payment_status: string
  payment_amount: string
  deposit_pending: boolean
  deposit_channel: 'mercadopago' | 'whatsapp'
  deposit_expires_at: string | null
}

const rows: DepositRow[] = Array.from({ length: 61 }, (_, index) => ({
  public_id: `deposit-${String(index).padStart(2, '0')}`,
  client_name: index === 0 ? 'Tie Z' : index === 1 ? 'Tie A' : `Client ${index}`,
  starts_at: '2027-01-10T12:00:00Z',
  ends_at: '2027-01-10T13:00:00Z',
  status: 'confirmed',
  service_name: 'Cut',
  service_id: 'service-1',
  staff_name: 'Ana',
  staff_id: 'staff-1',
  client_id: `client-${index}`,
  price_amount: '800.00',
  payment_status: index === 2 ? 'rejected' : 'pending',
  payment_amount: '200.00',
  deposit_pending: true,
  deposit_channel: index % 2 === 0 ? 'mercadopago' : 'whatsapp',
  deposit_expires_at:
    index < 2
      ? '2027-01-01T02:00:00Z'
      : index > 58
        ? null
        : new Date(Date.UTC(2027, 0, 2, index)).toISOString()
}))

const compareRows = (left: DepositRow, right: DepositRow) => {
  if (left.deposit_expires_at === null && right.deposit_expires_at !== null) return 1
  if (left.deposit_expires_at !== null && right.deposit_expires_at === null) return -1
  const expiryOrder = (left.deposit_expires_at ?? '').localeCompare(right.deposit_expires_at ?? '')
  return expiryOrder || left.public_id.localeCompare(right.public_id)
}

const orderedRows = [...rows].sort(compareRows)
let liveRows = orderedRows

const Harness = () => {
  const [filters, setFilters] = useState<AppointmentSearchFilters>({})
  const query = usePendingDepositAppointments(true, filters)
  const appointments = query.data?.pages.flatMap((page) => page.results) ?? []
  return (
    <div>
      <button
        type="button"
        onClick={() => void query.fetchNextPage()}
        disabled={!query.hasNextPage}
      >
        More deposits
      </button>
      <button type="button" onClick={() => setFilters({ client_name: 'Client' })}>
        Filter clients
      </button>
      <ul>
        {appointments.map((appointment) => (
          <li
            key={appointment.public_id}
            data-channel={appointment.deposit_channel}
            data-payment-status={appointment.payment_status}
            data-expires-at={appointment.deposit_expires_at ?? ''}
          >
            {appointment.public_id}
          </li>
        ))}
      </ul>
    </div>
  )
}

describe('pending deposit cursor integration', () => {
  beforeEach(() => {
    mockGet.mockReset()
    liveRows = orderedRows
    mockGet.mockImplementation(
      async (_url: string, { params }: { params: Record<string, unknown> }) => {
        const after = params.after as string | undefined
        const cursorIndex = after
          ? liveRows.findIndex((row) => row.public_id === after.slice(7))
          : -1
        let candidates = liveRows.slice(cursorIndex + 1)
        if (params.client_name === 'Client') {
          candidates = candidates.filter((row) => row.client_name.startsWith('Client'))
        }
        const page = candidates.slice(0, Number(params.page_size))
        const last = page.at(-1)
        const nextCursor =
          candidates.length > page.length && last ? `opaque:${last.public_id}` : null
        return { data: { results: page, total: candidates.length, next_cursor: nextCursor } }
      }
    )
  })

  it('traverses live results by opaque cursor, preserves server order, and resets after filters change', async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <Harness />
      </QueryClientProvider>
    )

    await waitFor(() => expect(screen.getAllByRole('listitem')).toHaveLength(50))
    expect(mockGet).toHaveBeenNthCalledWith(1, '/appointments/search', {
      params: { pending_deposits: true, page_size: 50, include_total: true }
    })
    expect(
      screen
        .getAllByRole('listitem')
        .slice(0, 2)
        .map((item) => item.textContent)
    ).toEqual(['deposit-00', 'deposit-01'])
    expect(screen.getByText('deposit-02')).toBeInTheDocument()
    expect(screen.getByText('deposit-02').closest('li')).toHaveAttribute(
      'data-payment-status',
      'rejected'
    )

    const paidBetweenPages = orderedRows[54]
    liveRows = orderedRows.filter((row) => row.public_id !== paidBetweenPages?.public_id)
    fireEvent.click(screen.getByRole('button', { name: 'More deposits' }))

    await waitFor(() => expect(screen.getAllByRole('listitem')).toHaveLength(60))
    expect(mockGet).toHaveBeenNthCalledWith(2, '/appointments/search', {
      params: {
        pending_deposits: true,
        page_size: 50,
        include_total: false,
        after: `opaque:${orderedRows[49]?.public_id}`
      }
    })
    const renderedIds = screen.getAllByRole('listitem').map((item) => item.textContent)
    expect(
      new Set(screen.getAllByRole('listitem').map((item) => item.getAttribute('data-channel')))
    ).toEqual(new Set(['mercadopago', 'whatsapp']))
    expect(
      screen
        .getAllByRole('listitem')
        .slice(-2)
        .every((item) => item.getAttribute('data-expires-at') === '')
    ).toBe(true)
    expect(renderedIds).toEqual(liveRows.map((row) => row.public_id))
    expect(new Set(renderedIds).size).toBe(renderedIds.length)
    expect(renderedIds).not.toContain(paidBetweenPages?.public_id)
    expect(mockGet.mock.calls.every(([, options]) => !('page' in options.params))).toBe(true)

    fireEvent.click(screen.getByRole('button', { name: 'Filter clients' }))
    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(3))
    expect(mockGet).toHaveBeenNthCalledWith(3, '/appointments/search', {
      params: { pending_deposits: true, page_size: 50, include_total: true, client_name: 'Client' }
    })
    await waitFor(() => expect(screen.getAllByRole('listitem')).toHaveLength(50))
    expect(
      screen.getAllByRole('listitem').every((item) => item.textContent?.startsWith('deposit-'))
    ).toBe(true)
  })
})
