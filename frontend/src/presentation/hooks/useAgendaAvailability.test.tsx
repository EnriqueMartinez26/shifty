import type { ReactNode } from 'react'

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { act, renderHook, waitFor } from '@testing-library/react'

import { useAgendaAvailability } from './useAgendaAvailability'
import { useCreateAppointment } from './useCalendarAgenda'

const mockLibres = jest.fn()
const mockReservar = jest.fn()
jest.mock('@application/services/AppointmentService', () => ({
  appointmentService: {
    listFreeSlots: (...args: unknown[]) => mockLibres(...args) as unknown,
    bookAppointment: (...args: unknown[]) => mockReservar(...args) as unknown
  }
}))

const DIA = '2099-10-01'
const slot = (hora: string) => ({ staffId: 'st-1', startsAt: `${DIA}T${hora}:00+00:00` })

const conCliente = () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const Wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  return Wrapper
}

beforeEach(() => {
  mockLibres.mockReset()
  mockReservar.mockReset()
})

it('al reabrir el alta no se ven los horarios de antes de cancelar o reprogramar', async () => {
  mockLibres.mockResolvedValueOnce([slot('13:00')])
  const wrapper = conCliente()
  const primera = renderHook(() => useAgendaAvailability('svc-1', DIA), { wrapper })
  await waitFor(() => expect(primera.result.current.data).toHaveLength(1))
  primera.unmount()
  // `gcTime: 0` limpia en el siguiente ciclo.
  await act(() => new Promise((resolve) => setTimeout(resolve, 0)))

  mockLibres.mockReturnValueOnce(new Promise(() => undefined))
  const segunda = renderHook(() => useAgendaAvailability('svc-1', DIA), { wrapper })

  expect(segunda.result.current.data).toBeUndefined()
  expect(segunda.result.current.isFetching).toBe(true)
})

it('la respuesta tardia de otra fecha no reemplaza a la elegida', async () => {
  let responderVieja: (value: unknown) => void = () => undefined
  mockLibres
    .mockReturnValueOnce(new Promise((resolve) => (responderVieja = resolve)))
    .mockResolvedValueOnce([slot('15:00')])
  const { result, rerender } = renderHook(({ date }) => useAgendaAvailability('svc-1', date), {
    wrapper: conCliente(),
    initialProps: { date: DIA }
  })
  rerender({ date: '2099-10-02' })
  await waitFor(() => expect(result.current.data).toEqual([slot('15:00')]))

  await act(async () => {
    responderVieja([slot('13:00')])
    await Promise.resolve()
  })

  expect(result.current.data).toEqual([slot('15:00')])
})

it('un alta rechazada vuelve a pedir los horarios', async () => {
  mockLibres.mockResolvedValueOnce([slot('13:00')]).mockResolvedValueOnce([])
  mockReservar.mockRejectedValue(new Error('409'))
  const { result } = renderHook(
    () => ({ libres: useAgendaAvailability('svc-1', DIA), crear: useCreateAppointment() }),
    { wrapper: conCliente() }
  )
  await waitFor(() => expect(result.current.libres.data).toHaveLength(1))

  await act(() => result.current.crear.mutateAsync({} as never).catch(() => undefined))

  await waitFor(() => expect(result.current.libres.data).toEqual([]))
})

it('un dia pasado no consulta: se carga con hora manual', () => {
  renderHook(() => useAgendaAvailability('svc-1', '2020-01-01'), { wrapper: conCliente() })
  expect(mockLibres).not.toHaveBeenCalled()
})
