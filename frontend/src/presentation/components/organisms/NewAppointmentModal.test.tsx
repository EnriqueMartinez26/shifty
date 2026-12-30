import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'

import { ConflictError, NetworkError, ServiceUnavailableError } from '@shared/errors'
import { argentinaLocalToUtcIso } from '@shared/utils/argentinaTime'

import { NewAppointmentModal } from './NewAppointmentModal'
import { orangeCtaGradient } from '../../../theme/colors'

const mockCrearTurno = jest.fn()
const mockRefrescarAgenda = jest.fn()

jest.mock('@presentation/hooks/useManagedServices', () => ({
  useManagedServices: () => ({ data: [{ id: 'svc-1', name: 'Corte', isActive: true }] })
}))

jest.mock('@presentation/hooks/useManagedStaff', () => ({
  useManagedStaff: () => ({
    data: [{ id: 'st-1', displayName: 'Lucia', isActive: true, serviceIds: ['svc-1'] }]
  })
}))

jest.mock('@presentation/hooks/useCalendarAgenda', () => ({
  useCreateAppointment: () => ({ mutateAsync: mockCrearTurno, isPending: false }),
  useRefreshAgenda: () => mockRefrescarAgenda
}))

let mockSlots: { staffId: string; startsAt: string }[] = []
jest.mock('@presentation/hooks/useAgendaAvailability', () => ({
  useAgendaAvailability: () => ({ data: mockSlots, isFetching: false, isError: false })
}))

// La busqueda de clientes tiene su suite: NewAppointmentModal.client.test.tsx.
jest.mock('@presentation/hooks/useClientPhoneSearch', () => ({
  useClientPhoneSearch: () => ({
    status: 'idle',
    candidates: [],
    truncated: false,
    sameUnresolved: false,
    retry: jest.fn()
  })
}))

jest.mock('@presentation/context/AuthContext', () => ({
  useAuth: () => ({ user: { public_id: 'st-1', role: 'store_admin' } })
}))

type Payload = {
  starts_at: string
  idempotency_key: string
  client_name: string
  client_email?: string
  notes?: string
}

const payloadDe = (llamada: number) => mockCrearTurno.mock.calls[llamada]?.[0] as Payload

const completarFormulario = (container: HTMLElement, fecha: string, hora: string) => {
  fireEvent.change(screen.getByDisplayValue('Seleccionar servicio...'), {
    target: { value: 'svc-1' }
  })
  fireEvent.change(screen.getByPlaceholderText('Ej: Juan Pérez'), {
    target: { value: 'Juan Perez' }
  })
  fireEvent.change(screen.getByLabelText('Teléfono'), {
    target: { value: '+5491155550101' }
  })
  const inputFecha = container.querySelector<HTMLInputElement>('input[type="date"]')
  const inputHora = container.querySelector<HTMLInputElement>('input[type="time"]')
  if (!inputFecha || !inputHora) throw new Error('el modal ya no tiene fecha u hora')
  fireEvent.change(inputFecha, { target: { value: fecha } })
  fireEvent.change(inputHora, { target: { value: hora } })
}

const crear = () => fireEvent.click(screen.getByRole('button', { name: 'Crear Turno' }))

describe('NewAppointmentModal', () => {
  // jsdom no implementa scrollIntoView: el test que lo stubea no lo deja
  // puesto para los siguientes (revisión de la PR #129).
  const scrollIntoViewOriginal = Element.prototype.scrollIntoView

  beforeEach(() => {
    mockSlots = []
    mockCrearTurno.mockReset()
    mockCrearTurno.mockResolvedValue('appt-1')
  })

  afterEach(() => {
    if (scrollIntoViewOriginal) Element.prototype.scrollIntoView = scrollIntoViewOriginal
    else delete (Element.prototype as Partial<Element>).scrollIntoView
  })

  it('asocia cada etiqueta visible con su control de formulario', () => {
    render(<NewAppointmentModal onClose={jest.fn()} />)

    for (const label of [
      'Servicio',
      'Profesional',
      'Fecha',
      'Hora',
      'Nombre del cliente',
      'Teléfono'
    ]) {
      expect(screen.getByLabelText(label)).toBeInTheDocument()
    }
  })

  it('email y notas arrancan plegados, y al abrirse toman el foco y viajan', async () => {
    const onClose = jest.fn()
    const { container } = render(<NewAppointmentModal onClose={onClose} />)
    expect(screen.queryByLabelText('Email para avisos de este turno')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Notas')).not.toBeInTheDocument()

    completarFormulario(container, '2026-10-01', '10:00')
    fireEvent.click(screen.getByRole('button', { name: 'Agregar email' }))
    const email = screen.getByLabelText('Email para avisos de este turno')
    expect(email).toHaveFocus()
    fireEvent.change(email, { target: { value: 'juan@example.com' } })
    fireEvent.click(screen.getByRole('button', { name: 'Agregar notas' }))
    fireEvent.change(screen.getByLabelText('Notas'), { target: { value: 'Llega tarde' } })
    crear()

    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(payloadDe(0)).toMatchObject({ client_email: 'juan@example.com', notes: 'Llega tarde' })
  })

  it('un horario libre completa la hora y el payload lleva ese mismo instante', async () => {
    mockSlots = [
      { staffId: 'st-2', startsAt: '2099-10-01T13:00:00+00:00' },
      { staffId: 'st-1', startsAt: '2099-10-01T13:00:00+00:00' },
      { staffId: 'st-1', startsAt: '2099-10-01T14:15:00+00:00' }
    ]
    const onClose = jest.fn()
    const { container } = render(<NewAppointmentModal onClose={onClose} />)
    completarFormulario(container, '2099-10-01', '08:00')

    // "Cualquiera": dos profesionales libres a las 10 son un solo horario.
    expect(screen.getAllByRole('button', { name: '10:00' })).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: '11:15' }))
    expect(screen.getByLabelText<HTMLInputElement>('Hora').value).toBe('11:15')
    expect(screen.getByRole('button', { name: '11:15' })).toHaveAttribute('aria-pressed', 'true')
    crear()

    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(new Date(payloadDe(0).starts_at).toISOString()).toBe('2099-10-01T14:15:00.000Z')
  })

  // Sin este filtro se ofrece el hueco de otro profesional y el alta se rechaza.
  it.each([
    ['el profesional solo ve sus horarios libres', true],
    ['al elegir un profesional solo quedan sus horarios libres', false]
  ])('%s', (_caso, isProfessional) => {
    mockSlots = [
      { staffId: 'st-2', startsAt: '2099-10-01T13:00:00+00:00' },
      { staffId: 'st-1', startsAt: '2099-10-01T14:15:00+00:00' }
    ]
    const { container } = render(
      <NewAppointmentModal onClose={jest.fn()} isProfessional={isProfessional} />
    )
    completarFormulario(container, '2099-10-01', '08:00')
    if (!isProfessional) {
      expect(screen.getByRole('button', { name: '10:00' })).toBeInTheDocument()
      fireEvent.change(screen.getByLabelText('Profesional'), { target: { value: 'st-1' } })
    }

    expect(screen.getByRole('button', { name: '11:15' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '10:00' })).not.toBeInTheDocument()
  })

  it('un dia pasado no sugiere horarios y se carga con hora manual', () => {
    const { container } = render(<NewAppointmentModal onClose={jest.fn()} />)
    completarFormulario(container, '2025-01-15', '13:00')

    expect(screen.queryByText(/horarios libres/i)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Crear Turno' })).not.toBeDisabled()
  })

  it('dice que falta completar mientras el boton esta deshabilitado', () => {
    render(<NewAppointmentModal onClose={jest.fn()} />)

    expect(
      screen.getByText('Falta completar: teléfono, nombre, servicio, hora.')
    ).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Teléfono'), { target: { value: '12ab' } })
    expect(screen.getByText(/^Falta completar: teléfono/)).toBeInTheDocument()
  })

  it('dos envios seguidos crean un solo turno', async () => {
    const onClose = jest.fn()
    const { container } = render(<NewAppointmentModal onClose={onClose} />)
    completarFormulario(container, '2026-10-01', '10:00')

    crear()
    crear()

    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(mockCrearTurno).toHaveBeenCalledTimes(1)
  })

  it('crea un turno pasado en el instante UTC de la hora argentina tipeada', async () => {
    // F11a-01: "13:00" se mandaba como 13:00 UTC. D-20260925-01: se aceptan
    // fechas pasadas para cargar turnos atrasados.
    const onClose = jest.fn()
    const { container } = render(<NewAppointmentModal onClose={onClose} />)

    completarFormulario(container, '2025-01-15', '13:00')
    crear()

    await waitFor(() => expect(onClose).toHaveBeenCalled())
    const payload = payloadDe(0)
    expect(payload.starts_at).toBe(argentinaLocalToUtcIso('2025-01-15', '13:00'))
    expect(payload.starts_at).toMatch(/^2025-01-15T16:00/)
  })

  it('reintentar tras un 409 reusa la clave; editar el formulario usa una nueva', async () => {
    mockCrearTurno.mockRejectedValue(
      new ConflictError('texto del servidor', { errorCode: 'OUT_OF_SCHEDULE' })
    )
    const { container } = render(<NewAppointmentModal onClose={jest.fn()} />)

    completarFormulario(container, '2026-10-01', '10:00')
    crear()
    expect(
      await screen.findByText('El profesional no atiende en ese horario. Elegí otro.')
    ).toBeInTheDocument()
    crear()
    await waitFor(() => expect(mockCrearTurno).toHaveBeenCalledTimes(2))

    fireEvent.change(screen.getByPlaceholderText('Ej: Juan Pérez'), {
      target: { value: 'Juan Perez Gomez' }
    })
    crear()
    await waitFor(() => expect(mockCrearTurno).toHaveBeenCalledTimes(3))

    expect(payloadDe(1).idempotency_key).toBe(payloadDe(0).idempotency_key)
    expect(payloadDe(2).idempotency_key).not.toBe(payloadDe(0).idempotency_key)
  })

  describe('sin saber si el turno quedo creado (2026-12-30)', () => {
    // El servidor de verdad: guarda por clave y la repite; otra clave es otro turno.
    let turnos: Map<string, Payload>
    const guardar = (payload: Payload) => {
      if (!turnos.has(payload.idempotency_key)) turnos.set(payload.idempotency_key, payload)
      return Promise.resolve('appt-1')
    }
    const guardarYPerderLaRespuesta = (error: Error) => (payload: Payload) => {
      void guardar(payload)
      return Promise.reject(error)
    }
    const reintentar = () => fireEvent.click(screen.getByRole('button', { name: 'Reintentar' }))
    const ocupado = () =>
      new ConflictError('Ese horario ya está ocupado.', {
        errorCode: 'APPOINTMENT_OVERLAP',
        statusCode: 409
      })

    beforeEach(() => {
      turnos = new Map()
      mockRefrescarAgenda.mockReset()
      mockCrearTurno.mockImplementation(guardar)
    })

    it.each([
      ['se corto la conexion', new NetworkError('x')],
      ['5xx', new ServiceUnavailableError('x', { statusCode: 503 })],
      ['un error que no es HTTP', new Error('x')],
      [
        'la misma clave sigue en proceso',
        new ConflictError('x', { errorCode: 'IDEMPOTENCY_IN_PROGRESS', statusCode: 409 })
      ]
    ])('%s: editar y reintentar no crea otro turno', async (_caso, error) => {
      mockCrearTurno.mockImplementationOnce(guardarYPerderLaRespuesta(error))
      const onClose = jest.fn()
      const { container } = render(<NewAppointmentModal onClose={onClose} />)
      completarFormulario(container, '2026-10-01', '10:00')
      fireEvent.click(screen.getByRole('button', { name: 'Agregar notas' }))
      crear()
      expect(await screen.findByRole('alert')).toHaveTextContent(/No sabemos si el turno se creó/)

      expect(screen.getByLabelText('Notas').matches(':disabled')).toBe(true)
      fireEvent.change(screen.getByLabelText('Notas'), { target: { value: 'Otra nota' } })
      reintentar()
      reintentar()

      await waitFor(() => expect(onClose).toHaveBeenCalled())
      expect(mockCrearTurno).toHaveBeenCalledTimes(2)
      expect(payloadDe(1)).toEqual(payloadDe(0))
      expect(turnos.size).toBe(1)
    })

    it('un 4xx al reintentar no libera otro alta: el horario puede ser el de ese turno', async () => {
      mockCrearTurno.mockImplementationOnce(guardarYPerderLaRespuesta(new NetworkError('x')))
      const { container } = render(<NewAppointmentModal onClose={jest.fn()} />)
      completarFormulario(container, '2026-10-01', '10:00')
      crear()
      await screen.findByRole('alert')
      mockCrearTurno.mockRejectedValueOnce(ocupado())
      reintentar()

      expect(await screen.findByText(/Buscalo en la Agenda antes de cargarlo/)).toBeInTheDocument()
      expect(screen.queryByText(/ya está ocupado/)).not.toBeInTheDocument()
      expect(screen.getByLabelText('Hora').matches(':disabled')).toBe(true)
      reintentar()
      await waitFor(() => expect(mockCrearTurno).toHaveBeenCalledTimes(3))
      expect(payloadDe(2)).toEqual(payloadDe(0))
    })

    it('la salida es revisar la Agenda, que se vuelve a pedir', async () => {
      mockCrearTurno.mockImplementationOnce(guardarYPerderLaRespuesta(new NetworkError('x')))
      const onClose = jest.fn()
      const { container } = render(<NewAppointmentModal onClose={onClose} />)
      completarFormulario(container, '2026-10-01', '10:00')
      crear()
      await screen.findByRole('alert')

      fireEvent.click(screen.getByRole('button', { name: 'Ver la Agenda' }))
      const pregunta = screen.getByRole('alertdialog', { name: /01\/10\/2026 a las 10:00/ })
      expect(onClose).not.toHaveBeenCalled()
      fireEvent.click(within(pregunta).getByRole('button', { name: 'Ver la Agenda' }))

      await waitFor(() => expect(onClose).toHaveBeenCalled())
      expect(mockRefrescarAgenda).toHaveBeenCalled()
      expect(mockCrearTurno).toHaveBeenCalledTimes(1)
    })

    it('un rechazo definitivo se corrige y viaja con otra clave', async () => {
      mockCrearTurno.mockRejectedValueOnce(ocupado())
      const onClose = jest.fn()
      const { container } = render(<NewAppointmentModal onClose={onClose} />)
      completarFormulario(container, '2026-10-01', '10:00')
      crear()
      await screen.findByRole('alert')
      expect(screen.getByLabelText('Hora').matches(':disabled')).toBe(false)
      fireEvent.change(screen.getByLabelText('Hora'), { target: { value: '11:00' } })
      crear()

      await waitFor(() => expect(onClose).toHaveBeenCalled())
      expect(payloadDe(1).idempotency_key).not.toBe(payloadDe(0).idempotency_key)
      expect([...turnos.values()]).toEqual([payloadDe(1)])
    })
  })

  it('el error del alta se lleva a la vista y toma el foco', async () => {
    // QA movil 2026-10-08: el 409 "no atiende en ese horario" quedaba a
    // top=-84px del formulario scrolleado y parecia que no pasaba nada.
    const scrollIntoView = jest.fn()
    Element.prototype.scrollIntoView = scrollIntoView
    mockCrearTurno.mockRejectedValue(
      new ConflictError('texto del servidor', { errorCode: 'OUT_OF_SCHEDULE' })
    )
    const { container } = render(<NewAppointmentModal onClose={jest.fn()} />)

    completarFormulario(container, '2026-10-01', '10:00')
    crear()

    const alerta = await screen.findByRole('alert')
    expect(alerta).toHaveTextContent('El profesional no atiende en ese horario. Elegí otro.')
    expect(scrollIntoView).toHaveBeenCalled()
    expect(alerta).toHaveFocus()
  })

  it('Crear Turno usa el naranja canonico del panel', () => {
    render(<NewAppointmentModal onClose={jest.fn()} />)
    expect(screen.getByRole('button', { name: 'Crear Turno' }).style.background).toBe(
      orangeCtaGradient
    )
  })

  it('el profesional no elige profesional: el backend le asigna su agenda', () => {
    const { unmount } = render(<NewAppointmentModal onClose={jest.fn()} />)
    expect(screen.getByDisplayValue('Cualquiera')).toBeInTheDocument()
    unmount()

    render(<NewAppointmentModal onClose={jest.fn()} isProfessional />)
    expect(screen.queryByDisplayValue('Cualquiera')).not.toBeInTheDocument()
  })
})
