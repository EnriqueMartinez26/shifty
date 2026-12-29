import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'

import { CalendarContainer } from './CalendarContainer'

// QA 2026-12 (#387): una accion completada desde el detalle desmontaba el
// boton enfocado al refrescar la agenda; el foco caia en body y Escape dejaba
// de cerrar el detalle.
const mockCancel = jest.fn()
const mockConfirm = jest.fn()
const mockRelease = jest.fn()
const mockReschedule = jest.fn()
const idleMutation = { mutateAsync: jest.fn(), isPending: false }

// Domingo 20/09/2026, turno a las 14:00 de Argentina: no empezo.
const appointmentOf = (status: string) => ({
  id: 'appt-1',
  status,
  staffId: 'st-1',
  staffName: 'Ana Gomez',
  clientName: 'Luis Propio',
  servicesLabel: 'Corte',
  serviceName: 'Corte',
  clientPhone: null,
  clientHasEmail: true,
  serviceId: 'svc-1',
  timeSpan: {
    getStartsAt: () => new Date('2026-09-20T17:00:00.000Z'),
    getEndsAt: () => new Date('2026-09-20T18:00:00.000Z')
  }
})

let mockAppointments = [appointmentOf('confirmed')]

jest.mock('../hooks/useAppointmentBlocks', () => ({
  useAppointmentBlocks: () => ({ data: [], isLoading: false, error: null }),
  useBlockTemplates: () => ({ data: [], isLoading: false, error: null }),
  useBlockPreview: () => idleMutation,
  useCreateAppointmentBlock: () => idleMutation,
  useCreateRecurringAppointmentBlock: () => idleMutation,
  useDeleteAppointmentBlock: () => idleMutation,
  useUpdateAppointmentBlock: () => idleMutation
}))

// El mock lee `mockAppointments` en cada render: cambiarlo dentro de la
// mutacion equivale al refetch que trae el estado nuevo.
jest.mock('../hooks/useCalendarAgenda', () => ({
  useCalendarAgenda: () => ({
    data: { appointments: mockAppointments, total: mockAppointments.length },
    isLoading: false,
    error: null,
    refetch: jest.fn()
  }),
  useCancelAppointment: () => ({ mutateAsync: mockCancel, isPending: false }),
  useCompleteAppointment: () => idleMutation,
  useConfirmAppointment: () => ({ mutateAsync: mockConfirm, isPending: false }),
  useMarkAbsentAppointment: () => idleMutation,
  useReleaseAppointment: () => ({ mutateAsync: mockRelease, isPending: false }),
  useRescheduleAppointment: () => ({ mutateAsync: mockReschedule, isPending: false })
}))

jest.mock('../hooks/useManagedStaff', () => ({
  useManagedStaff: () => ({
    data: [{ id: 'st-1', displayName: 'Ana Gomez', isActive: true, schedules: [] }],
    isLoading: false,
    error: null
  })
}))

jest.mock('../hooks/useStores', () => ({
  useStoreSettings: () => ({
    data: { name: 'Peluqueria Sol', slug: 'sol', business_hours: {} }
  })
}))

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: { role: 'store_admin', is_global_admin: false, public_id: 'adm-1' } })
}))

jest.mock('../components/organisms/NewAppointmentModal', () => ({
  NewAppointmentModal: () => null
}))

jest.mock('../hooks/useStoreWriteAccess', () => ({
  useStoreWriteAccess: () => ({ readOnly: false, reason: null })
}))

const openerOf = (clientName: string) => {
  const card = screen.getByText(clientName).closest('article')
  if (!(card instanceof HTMLElement)) throw new Error(`No encontre la tarjeta de ${clientName}`)
  return within(card).getByTestId('agenda-event-row-action')
}

const openDetail = () => {
  const opener = openerOf('Luis Propio')
  opener.focus()
  fireEvent.click(opener)
  return screen.getByRole('dialog', { name: 'Luis Propio' })
}

const runAction = async (detail: HTMLElement, actionName: string, confirmName: string) => {
  const action = within(detail).getByRole('button', { name: actionName })
  action.focus()
  fireEvent.click(action)
  const confirmation = await screen.findByRole('alertdialog')
  fireEvent.click(within(confirmation).getByRole('button', { name: confirmName }))
  await waitFor(() =>
    expect(within(detail).queryByRole('button', { name: actionName })).not.toBeInTheDocument()
  )
}

describe('CalendarContainer - foco del detalle despues de una accion (#387)', () => {
  beforeEach(() => {
    jest.useFakeTimers({ now: new Date('2026-09-20T15:30:00.000Z') })
    window.localStorage.clear()
    mockCancel.mockReset()
    mockConfirm.mockReset()
    mockRelease.mockReset()
    mockReschedule.mockReset()
    mockAppointments = [appointmentOf('confirmed')]
  })

  afterEach(() => {
    jest.useRealTimers()
  })

  it.each([
    {
      path: 'cancelar',
      initial: 'confirmed',
      next: 'cancelled',
      action: 'Cancelar turno',
      confirmName: 'Cancelar turno',
      mutation: mockCancel
    },
    {
      path: 'confirmar',
      initial: 'pending',
      next: 'confirmed',
      action: 'Confirmar turno',
      confirmName: 'Confirmar',
      mutation: mockConfirm
    },
    {
      path: 'liberar',
      initial: 'pending_payment',
      next: 'expired',
      action: 'Liberar turno pendiente',
      confirmName: 'Confirmar',
      mutation: mockRelease
    }
  ])(
    '$path: el foco queda en el detalle, Escape lo cierra y vuelve a "Ver turno"',
    async ({ initial, next, action, confirmName, mutation }) => {
      mockAppointments = [appointmentOf(initial)]
      mutation.mockImplementation(async () => {
        mockAppointments = [appointmentOf(next)]
      })
      render(<CalendarContainer />)
      const detail = openDetail()
      expect(document.activeElement).toBe(
        within(detail).getByRole('button', { name: 'Cerrar detalle del turno' })
      )

      await runAction(detail, action, confirmName)

      expect(mutation).toHaveBeenCalledWith('appt-1')
      const close = within(detail).getByRole('button', { name: 'Cerrar detalle del turno' })
      await waitFor(() => expect(document.activeElement).toBe(close))

      fireEvent.keyDown(close, { key: 'Escape' })
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(document.activeElement).toBe(openerOf('Luis Propio'))
    }
  )

  it('ConfirmDialog va por encima del detalle y Escape cierra solo la confirmacion', async () => {
    render(<CalendarContainer />)
    const detail = openDetail()
    const action = within(detail).getByRole('button', { name: 'Cancelar turno' })
    action.focus()
    fireEvent.click(action)

    const confirmation = await screen.findByRole('alertdialog')
    expect(confirmation.className).toContain('z-[110]')
    expect(detail.parentElement?.className).toContain('z-50')

    fireEvent.keyDown(within(confirmation).getByRole('button', { name: 'Volver' }), {
      key: 'Escape'
    })

    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: 'Luis Propio' })).toBe(detail)
    expect(document.activeElement).toBe(action)
    expect(mockCancel).not.toHaveBeenCalled()
  })

  it('al reprogramar con éxito cierra el detalle viejo y devuelve foco a la agenda', async () => {
    mockReschedule.mockImplementation(async () => {
      mockAppointments = []
    })
    render(<CalendarContainer />)
    const detail = openDetail()
    fireEvent.click(within(detail).getByRole('button', { name: 'Reprogramar turno' }))
    const form = screen.getByRole('dialog', { name: 'Reprogramar turno' })
    fireEvent.change(within(form).getByLabelText('Nueva fecha'), {
      target: { value: '2026-09-21' }
    })
    fireEvent.change(within(form).getByLabelText('Nueva hora'), {
      target: { value: '10:30' }
    })
    fireEvent.click(within(form).getByRole('button', { name: 'Reprogramar' }))

    await waitFor(() =>
      expect(mockReschedule).toHaveBeenCalledWith(expect.objectContaining({ id: 'appt-1' }))
    )
    await waitFor(() => expect(detail).not.toBeInTheDocument())
    expect(screen.queryByRole('dialog', { name: 'Reprogramar turno' })).not.toBeInTheDocument()
    const agendaHeading = screen.getByRole('heading', { name: 'Agenda' })
    await waitFor(() => expect(document.activeElement).toBe(agendaHeading))
  })

  it('si falla la reprogramación conserva el detalle y los datos editados', async () => {
    mockReschedule.mockRejectedValue(new Error('No se pudo guardar'))
    render(<CalendarContainer />)
    const detail = openDetail()
    fireEvent.click(within(detail).getByRole('button', { name: 'Reprogramar turno' }))
    const form = screen.getByRole('dialog', { name: 'Reprogramar turno' })
    const date = within(form).getByLabelText('Nueva fecha')
    const time = within(form).getByLabelText('Nueva hora')
    fireEvent.change(date, { target: { value: '2026-09-21' } })
    fireEvent.change(time, { target: { value: '10:30' } })
    fireEvent.click(within(form).getByRole('button', { name: 'Reprogramar' }))

    await waitFor(() => expect(mockReschedule).toHaveBeenCalled())
    expect(screen.getByRole('dialog', { name: 'Luis Propio' })).toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: 'Reprogramar turno' })).toBeInTheDocument()
    expect((date as HTMLInputElement).value).toBe('2026-09-21')
    expect((time as HTMLInputElement).value).toBe('10:30')
  })
})
