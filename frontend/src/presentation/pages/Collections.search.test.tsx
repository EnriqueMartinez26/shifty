import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { render, screen } from '@testing-library/react'

import CollectionsPage, { CollectionsView } from './Collections'

const mockGet = jest.fn()

jest.mock('@infrastructure/http/client', () => ({
  __esModule: true,
  default: { get: (...args: unknown[]) => mockGet(...args) }
}))

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: { role: 'professional', is_global_admin: false } })
}))

jest.mock('../hooks/useStores', () => ({
  useStoreFeatureFlags: () => ({ data: { flags: { payments: true } } })
}))

jest.mock('../hooks/useStoreWriteAccess', () => ({
  useStoreWriteAccess: () => ({ readOnly: false, reason: null })
}))

// #405: keep the observed RED until the pending-deposit HTTP contract is available.
it.skip('shows the next deposit to expire even when it falls outside the first start-time page', async () => {
  const hour = 60 * 60 * 1000
  const now = Date.now()
  const soonestIndex = 55
  const deposits = Array.from({ length: 61 }, (_, index) => ({
    deadline: now + (index === soonestIndex ? hour : (index + 2) * hour),
    appointment: {
      public_id: `appt-${index}`,
      client_name: `Cliente ${index}`,
      service_name: 'Corte',
      staff_name: 'Ana',
      starts_at: new Date(now + (200 - index) * hour).toISOString(),
      status: 'pending_payment',
      price_amount: '3200.00',
      payment_status: 'pending',
      payment_amount: '800.00'
    }
  }))
  // Model the observed contract: start-time order with an opaque next cursor;
  // the wire projection omits the deposit deadline.
  mockGet.mockImplementation(
    async (_url: string, { params }: { params: { after?: string; page_size: number } }) => {
      const start = Number(params.after ?? 0)
      const end = start + params.page_size
      return {
        data: {
          results: deposits.slice(start, end).map(({ appointment }) => appointment),
          total: deposits.length,
          next_cursor: end < deposits.length ? String(end) : null
        }
      }
    }
  )
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

  render(
    <QueryClientProvider client={queryClient}>
      <CollectionsPage />
    </QueryClientProvider>
  )

  const later = await screen.findByText('Cliente 0')
  const nextDeposit = deposits.reduce((soonest, deposit) =>
    deposit.deadline < soonest.deadline ? deposit : soonest
  )
  const next = screen.queryByText(nextDeposit.appointment.client_name)
  expect(next).not.toBeNull()
  expect(next?.compareDocumentPosition(later)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
})

const suppliedDeposit = (
  id: string,
  expiresAt: string | null,
  startsAt = '2027-01-10T12:00:00Z'
) => ({
  appointment: {
    public_id: id,
    client_name: `Cliente de prueba ${id}`,
    client_id: `client-${id}`,
    service_name: 'Corte',
    service_id: 'service-1',
    staff_name: 'Ana',
    staff_id: 'staff-1',
    starts_at: startsAt,
    ends_at: '2027-01-10T13:00:00Z',
    status: 'confirmed',
    price_amount: '800.00',
    payment_status: 'pending',
    payment_amount: '800.00'
  },
  pendingDeposit: { expiresAt }
})

const renderSuppliedPages = (pages: readonly (readonly ReturnType<typeof suppliedDeposit>[])[]) => {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

  return render(
    <QueryClientProvider client={queryClient}>
      <CollectionsView
        appointmentsQuery={{
          pages,
          error: null,
          fetchStatus: 'idle',
          isLoading: false,
          isFetching: false,
          refetch: jest.fn()
        }}
      />
    </QueryClientProvider>
  )
}

describe('Collections pending-deposit consumer', () => {
  it('shows the supplied expiry in Argentina time, not the appointment time', () => {
    const expiry = '2027-01-01T02:00:00Z'
    renderSuppliedPages([[suppliedDeposit('next', expiry)]])

    const deadline = screen.getByText('31/12/2026, 23:00')
    expect(deadline.tagName).toBe('TIME')
    expect(deadline).toHaveAttribute('datetime', expiry)
  })

  it('keeps an authoritatively identified deposit with null expiry without inventing a deadline', () => {
    const { container } = renderSuppliedPages([[suppliedDeposit('no-deadline', null)]])

    expect(screen.getByText(/^Seña pendiente/)).toBeInTheDocument()
    expect(container.querySelector('time')).toBeNull()
  })

  it('renders all 61 supplied rows once in expiry order, keeping the source tie-break across pages', () => {
    const first = suppliedDeposit('next', '2027-01-01T02:00:00Z')
    const rest = Array.from({ length: 58 }, (_, index) =>
      suppliedDeposit(
        String(index),
        new Date(Date.UTC(2027, 0, 2, index)).toISOString(),
        '2027-01-02T02:00:00Z'
      )
    )
    // The source puts Z before A despite identical deadlines and opposite appointment order.
    const z = suppliedDeposit('Z', '2027-01-06T12:00:00Z', '2027-01-08T12:00:00Z')
    const a = suppliedDeposit('A', '2027-01-06T12:00:00Z', '2027-01-07T12:00:00Z')
    const firstPage = [first, ...rest, z]
    renderSuppliedPages([firstPage, [a]])

    expect(screen.getAllByText(/^Cliente de prueba /).map((node) => node.textContent)).toEqual(
      [...firstPage, a].map(({ appointment }) => appointment.client_name)
    )
  })
})
