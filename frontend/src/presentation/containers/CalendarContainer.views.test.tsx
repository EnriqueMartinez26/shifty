import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'

import { CalendarContainer } from './CalendarContainer'

// Caracterizacion antes de partir el contenedor (F11c-08): fija lo que hoy
// hacen las vistas, el orden de los eventos y la navegacion. No es un bug.

const mockDeleteBlock = jest.fn()
const idleMutation = { mutateAsync: jest.fn(), isPending: false }

const appointmentOf = (
  id: string,
  clientName: string,
  startsAt: string,
  endsAt: string,
  status = 'confirmed'
) => ({
  id,
  status,
  staffId: 'st-1',
  staffName: 'Ana Gomez',
  clientName,
  servicesLabel: 'Corte',
  serviceName: 'Corte',
  clientPhone: null,
  serviceId: 'svc-1',
  timeSpan: {
    getStartsAt: () => new Date(startsAt),
    getEndsAt: () => new Date(endsAt)
  }
})

const blockOf = (publicId: string, reason: string, startsAt: string, endsAt: string) => ({
  public_id: publicId,
  staff_id: 'st-1',
  starts_at: startsAt,
  ends_at: endsAt,
  reason,
  is_active: true
})

type MockAppointment = ReturnType<typeof appointmentOf>
type MockBlock = ReturnType<typeof blockOf>

let mockAppointments: MockAppointment[] = []
let mockBlocks: MockBlock[] = []
let mockTotal: number | null = null
let mockBusinessHours: Record<string, { open: string; close: string }[]> = {}
let mockAgendaRanges: Array<[string, string]> = []

jest.mock('../hooks/useAppointmentBlocks', () => ({
  useAppointmentBlocks: () => ({ data: mockBlocks, isLoading: false, error: null }),
  useBlockTemplates: () => ({ data: [], isLoading: false, error: null }),
  useBlockPreview: () => idleMutation,
  useCreateAppointmentBlock: () => idleMutation,
  useCreateRecurringAppointmentBlock: () => idleMutation,
  useDeleteAppointmentBlock: () => ({ mutateAsync: mockDeleteBlock, isPending: false }),
  useUpdateAppointmentBlock: () => idleMutation
}))

jest.mock('../hooks/useCalendarAgenda', () => ({
  useCalendarAgenda: (from: string, to: string) => {
    mockAgendaRanges.push([from, to])
    return {
      data: { appointments: mockAppointments, total: mockTotal ?? mockAppointments.length },
      isLoading: false,
      error: null,
      refetch: jest.fn()
    }
  },
  useCancelAppointment: () => idleMutation,
  useCompleteAppointment: () => idleMutation,
  useConfirmAppointment: () => idleMutation,
  useMarkAbsentAppointment: () => idleMutation,
  useReleaseAppointment: () => idleMutation,
  useRescheduleAppointment: () => idleMutation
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
    data: { name: 'Peluqueria Sol', slug: 'sol', business_hours: mockBusinessHours }
  })
}))

const mockUser = { role: 'store_admin', is_global_admin: false, public_id: 'adm-1' }
jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: mockUser })
}))

jest.mock('../components/organisms/NewAppointmentModal', () => ({
  NewAppointmentModal: () => null
}))

let mockWriteAccess = { readOnly: false, reason: 'Tienda suspendida' }
jest.mock('../hooks/useStoreWriteAccess', () => ({
  useStoreWriteAccess: () => mockWriteAccess
}))

const chooseView = (label: 'Agenda del día' | 'Día' | 'Semana' | 'Mes' | 'Lista') => {
  fireEvent.click(screen.getByRole('button', { name: label }))
}

/** Celda de un dia en las vistas semana y mes, por su rotulo `dd/MM`. */
const dayCell = (label: string) => {
  const cell = screen.getByText(label).parentElement?.parentElement
  if (!(cell instanceof HTMLElement)) throw new Error(`No encontre la celda del ${label}`)
  return cell
}

const timelinePanel = () => {
  const panel = screen.getByRole('heading', { name: 'Bloqueos y ausencias' }).parentElement
  if (!(panel instanceof HTMLElement)) throw new Error('No encontre el panel de bloqueos')
  return panel
}

const arrow = (container: HTMLElement, direction: 'left' | 'right') => {
  const button = container.querySelector(`.lucide-chevron-${direction}`)?.closest('button')
  if (!button) throw new Error(`No encontre la flecha ${direction}`)
  return button
}

/** `a` aparece antes que `b` en el documento. */
const precedes = (a: HTMLElement, b: HTMLElement) =>
  Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING)

/** Tarjeta (`article`) de un evento, por el nombre del cliente o el motivo. */
const eventCard = (title: string) => {
  const card = screen.getByText(title).closest('article')
  if (!(card instanceof HTMLElement)) throw new Error(`No encontre la tarjeta de ${title}`)
  return card
}

const firstByText = (text: string) => {
  const [first] = screen.getAllByText(text)
  if (!first) throw new Error(`No encontre ${text}`)
  return first
}

describe('CalendarContainer - vistas, orden y navegacion (F11c-08)', () => {
  beforeEach(() => {
    // Domingo 20/09/2026, 12:30 en Argentina.
    jest.useFakeTimers({ now: new Date('2026-09-20T15:30:00.000Z') })
    mockDeleteBlock.mockReset()
    mockAppointments = []
    mockBlocks = []
    mockTotal = null
    mockBusinessHours = { sun: [{ open: '09:00', close: '21:00' }] }
    mockUser.role = 'store_admin'
    mockWriteAccess = { readOnly: false, reason: 'Tienda suspendida' }
    window.localStorage.clear()
    window.localStorage.setItem('shifty.agenda.view:adm-1', 'day')
  })

  afterEach(() => {
    jest.useRealTimers()
  })

  describe('agrupan por dia argentino', () => {
    // 01:30 UTC del 15 es 22:30 del 14 en Argentina.
    const lateNight = () =>
      appointmentOf(
        'appt-late',
        'Nora Tarde',
        '2026-09-15T01:30:00.000Z',
        '2026-09-15T02:30:00.000Z'
      )

    it('semana: el turno de las 22:30 del 14 cae en la celda del 14, no del 15', () => {
      mockAppointments = [lateNight()]
      render(<CalendarContainer />)
      chooseView('Semana')

      expect(within(dayCell('14/09')).getByText('Nora Tarde')).toBeInTheDocument()
      expect(within(dayCell('15/09')).queryByText('Nora Tarde')).not.toBeInTheDocument()
      expect(within(dayCell('15/09')).getByText('Sin eventos')).toBeInTheDocument()
    })

    it('mes: el turno de las 22:30 del 14 cae en la celda del 14, no del 15', () => {
      mockAppointments = [lateNight()]
      render(<CalendarContainer />)
      chooseView('Mes')

      expect(within(dayCell('14/09')).getByText('Nora Tarde')).toBeInTheDocument()
      expect(within(dayCell('15/09')).queryByText('Nora Tarde')).not.toBeInTheDocument()
    })

    it('lista: muestra los eventos del rango en orden cronologico y en hora argentina', () => {
      mockAppointments = [
        appointmentOf(
          'appt-b',
          'Bruno Despues',
          '2026-09-23T13:00:00.000Z',
          '2026-09-23T14:00:00.000Z'
        ),
        appointmentOf(
          'appt-a',
          'Alba Antes',
          '2026-09-21T01:30:00.000Z',
          '2026-09-21T02:30:00.000Z'
        )
      ]
      render(<CalendarContainer />)
      chooseView('Lista')

      expect(precedes(screen.getByText('Alba Antes'), screen.getByText('Bruno Despues'))).toBe(true)
      const alba = within(eventCard('Alba Antes'))
      expect(alba.getByTestId('agenda-event-time')).toHaveTextContent(/22:30.*23:30/)
      expect(alba.getByText('Corte · Ana Gomez')).toBeInTheDocument()
      const bruno = within(eventCard('Bruno Despues'))
      expect(bruno.getByTestId('agenda-event-time')).toHaveTextContent(/10:00.*11:00/)
      expect(bruno.getByText('Corte · Ana Gomez')).toBeInTheDocument()
    })
  })

  // En el telefono el mes es una lista y muestra todos (QA movil 2026-10-08):
  // el resto queda oculto solo desde md.
  it('mes muestra cuatro eventos por dia y "+N eventos" con el resto', () => {
    mockAppointments = [1, 2, 3, 4, 5, 6].map((n) =>
      appointmentOf(
        `appt-${n}`,
        `Cliente ${n}`,
        `2026-09-15T${10 + n}:00:00.000Z`,
        `2026-09-15T${10 + n}:30:00.000Z`
      )
    )
    render(<CalendarContainer />)
    chooseView('Mes')

    const cell = within(dayCell('15/09'))
    for (const n of [1, 2, 3, 4]) expect(cell.getByText(`Cliente ${n}`)).toBeInTheDocument()
    const onlyOnPhone = (text: string) => cell.getByText(text).closest('[class~="md:hidden"]')
    for (const n of [1, 2, 3, 4]) expect(onlyOnPhone(`Cliente ${n}`)).toBeNull()
    expect(onlyOnPhone('Cliente 5')).not.toBeNull()
    expect(onlyOnPhone('Cliente 6')).not.toBeNull()
    const showMore = cell.getByRole('button', { name: 'Mostrar 2 eventos más del 15/09' })
    expect(showMore).toHaveAttribute('aria-expanded', 'false')
    expect(showMore).toHaveClass('min-h-12', 'min-w-12')
    fireEvent.click(showMore)
    expect(showMore).toHaveAttribute('aria-expanded', 'true')
    expect(showMore).toHaveAttribute('aria-label', 'Mostrar menos eventos del 15/09')
  })

  it('semana muestra todos los eventos del dia, sin "+N eventos"', () => {
    mockAppointments = [1, 2, 3, 4, 5, 6].map((n) =>
      appointmentOf(
        `appt-${n}`,
        `Cliente ${n}`,
        `2026-09-15T${10 + n}:00:00.000Z`,
        `2026-09-15T${10 + n}:30:00.000Z`
      )
    )
    render(<CalendarContainer />)
    chooseView('Semana')

    const cell = within(dayCell('15/09'))
    for (const n of [1, 2, 3, 4, 5, 6]) expect(cell.getByText(`Cliente ${n}`)).toBeInTheDocument()
    expect(cell.queryByText(/eventos$/)).not.toBeInTheDocument()
  })

  it('a igual horario va primero el bloqueo, despues la ausencia y al final el turno', () => {
    mockAppointments = [
      appointmentOf(
        'appt-ok',
        'Luis Presente',
        '2026-09-20T17:00:00.000Z',
        '2026-09-20T18:00:00.000Z'
      ),
      appointmentOf(
        'appt-abs',
        'Pedro Ausente',
        '2026-09-20T17:00:00.000Z',
        '2026-09-20T18:00:00.000Z',
        'absent'
      )
    ]
    mockBlocks = [
      blockOf('blk-1', 'Tramite', '2026-09-20T17:00:00.000Z', '2026-09-20T18:00:00.000Z')
    ]
    render(<CalendarContainer />)
    chooseView('Lista')

    const block = firstByText('Tramite')
    const absence = firstByText('Pedro Ausente')
    const appointment = firstByText('Luis Presente')
    expect(precedes(block, absence)).toBe(true)
    expect(precedes(absence, appointment)).toBe(true)
  })

  it('un turno "absent" se clasifica como ausencia: va al panel y no ofrece acciones', () => {
    mockAppointments = [
      appointmentOf(
        'appt-ok',
        'Luis Presente',
        '2026-09-20T17:00:00.000Z',
        '2026-09-20T18:00:00.000Z'
      ),
      appointmentOf(
        'appt-abs',
        'Pedro Ausente',
        '2026-09-20T18:00:00.000Z',
        '2026-09-20T19:00:00.000Z',
        'absent'
      )
    ]
    render(<CalendarContainer />)

    const panel = within(timelinePanel())
    expect(panel.getByText('Pedro Ausente')).toBeInTheDocument()
    expect(panel.getByText('Ausencia')).toBeInTheDocument()
    expect(panel.queryByText('Luis Presente')).not.toBeInTheDocument()

    const cardOf = (name: string) => {
      const card = firstByText(name).closest('.absolute')
      if (!(card instanceof HTMLElement)) throw new Error(`No encontre la tarjeta de ${name}`)
      return within(card)
    }
    expect(
      cardOf('Luis Presente').getByRole('button', { name: 'Cancelar turno' })
    ).toBeInTheDocument()
    expect(cardOf('Pedro Ausente').queryAllByRole('button')).toHaveLength(0)
  })

  it('avisa "Se muestran N de M turnos" cuando la agenda vino recortada', () => {
    mockAppointments = [
      appointmentOf(
        'appt-1',
        'Luis Presente',
        '2026-09-20T17:00:00.000Z',
        '2026-09-20T18:00:00.000Z'
      )
    ]
    mockTotal = 5
    render(<CalendarContainer />)

    const rangeStatus = screen
      .getAllByRole('status')
      .find((status) => status.textContent?.startsWith('Se muestran 1 de 5 turnos de este rango.'))
    expect(rangeStatus).toBeDefined()
    expect(rangeStatus).toHaveTextContent('Se muestran 1 de 5 turnos de este rango.')
    expect(rangeStatus).toHaveTextContent('Pasá a día o semana')
  })

  it('sin recorte no hay aviso de turnos', () => {
    mockAppointments = [
      appointmentOf(
        'appt-1',
        'Luis Presente',
        '2026-09-20T17:00:00.000Z',
        '2026-09-20T18:00:00.000Z'
      )
    ]
    render(<CalendarContainer />)

    expect(screen.queryByText(/^Se muestran/)).not.toBeInTheDocument()
  })

  it('"Editar" precarga el bloqueo en el formulario, con su dia y hora argentinos', () => {
    // 00:30 UTC del 16 es 21:30 del 15 en Argentina.
    mockBlocks = [
      blockOf('blk-1', 'Tramite', '2026-09-16T00:30:00.000Z', '2026-09-16T01:30:00.000Z')
    ]
    render(<CalendarContainer />)
    chooseView('Semana')

    const valueOf = (label: string) => (screen.getByLabelText(label) as HTMLInputElement).value

    expect(valueOf('Motivo interno')).toBe('No atender')
    fireEvent.click(within(timelinePanel()).getByRole('button', { name: 'Editar' }))

    expect(valueOf('Motivo interno')).toBe('Tramite')
    expect(valueOf('Fecha')).toBe('2026-09-15')
    expect(valueOf('Desde')).toBe('21:30')
    expect(valueOf('Hasta')).toBe('22:30')
    expect(screen.getByRole('button', { name: 'Actualizar bloqueo' })).toBeInTheDocument()
  })

  it('"Desactivar" llama al mutation con el bloqueo y avisa "Bloqueo desactivado"', async () => {
    mockDeleteBlock.mockResolvedValue(undefined)
    mockBlocks = [
      blockOf('blk-1', 'Tramite', '2026-09-20T17:00:00.000Z', '2026-09-20T18:00:00.000Z')
    ]
    render(<CalendarContainer />)

    fireEvent.click(within(timelinePanel()).getByRole('button', { name: 'Desactivar' }))

    await waitFor(() => expect(mockDeleteBlock).toHaveBeenCalledWith('blk-1'))
    expect(await screen.findByText('Bloqueo desactivado')).toBeInTheDocument()
  })

  // 2026-10-01: con la tienda suspendida cada accion fallaba con 402 en vez de
  // verse deshabilitada (FF-15). PATCH y DELETE /appointment-blocks/{id} no
  // estan en SUSPENSION_ALLOWED_WRITES.
  it('con la tienda suspendida "Editar" y "Desactivar" quedan deshabilitados con el motivo', () => {
    mockWriteAccess = { readOnly: true, reason: 'Tienda suspendida' }
    mockBlocks = [
      blockOf('blk-1', 'Tramite', '2026-09-20T17:00:00.000Z', '2026-09-20T18:00:00.000Z')
    ]
    render(<CalendarContainer />)

    for (const name of ['Editar', 'Desactivar']) {
      const button = within(timelinePanel()).getByRole('button', { name })
      expect(button).toBeDisabled()
      expect(button).toHaveAttribute('title', 'Tienda suspendida')
    }
    fireEvent.click(within(timelinePanel()).getByRole('button', { name: 'Desactivar' }))
    expect(mockDeleteBlock).not.toHaveBeenCalled()
    // Tocar el bloqueo en la vista de dia tampoco abre su edicion.
    expect(screen.getByRole('button', { name: /^Tramite/ })).toBeDisabled()
  })

  it('el hueco cerrado de la jornada partida arranca colapsado y se expande', () => {
    mockBusinessHours = {
      sun: [
        { open: '09:00', close: '13:00' },
        { open: '16:00', close: '20:00' }
      ]
    }
    render(<CalendarContainer />)

    const gap = screen.getByTitle('Cerrado 13:00 - 16:00')
    expect(gap).toHaveAttribute('aria-expanded', 'false')
    expect(gap).toHaveTextContent('▸ Cerrado')

    fireEvent.click(gap)

    expect(screen.getByTitle('Cerrado 13:00 - 16:00')).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByTitle('Cerrado 13:00 - 16:00')).toHaveTextContent('▾ Cerrado')
  })

  // La cabecera expone fecha completa en español argentino.
  it.each([
    ['Día', 'sábado 19 de septiembre de 2026', 'lunes 21 de septiembre de 2026'],
    ['Semana', 'domingo 13 de septiembre de 2026', 'domingo 27 de septiembre de 2026'],
    ['Mes', 'jueves 20 de agosto de 2026', 'martes 20 de octubre de 2026']
  ] as const)('la vista %s salta hacia atras a %s y hacia adelante a %s', (view, back, forward) => {
    const { container } = render(<CalendarContainer />)
    chooseView(view)
    expect(screen.getByText('domingo 20 de septiembre de 2026')).toBeInTheDocument()

    fireEvent.click(arrow(container, 'left'))
    expect(screen.getByText(back)).toBeInTheDocument()

    fireEvent.click(arrow(container, 'right'))
    fireEvent.click(arrow(container, 'right'))
    expect(screen.getByText(forward)).toBeInTheDocument()
  })

  it('recorre meses completos desde el último día y conserva el día ancla', () => {
    jest.setSystemTime(new Date('2026-01-31T15:30:00.000Z'))
    const { container } = render(<CalendarContainer />)
    chooseView('Mes')

    expect(screen.getByText('sábado 31 de enero de 2026')).toBeInTheDocument()

    fireEvent.click(arrow(container, 'right'))
    expect(screen.getByText('sábado 28 de febrero de 2026')).toBeInTheDocument()

    fireEvent.click(arrow(container, 'left'))
    expect(screen.getByText('sábado 31 de enero de 2026')).toBeInTheDocument()

    fireEvent.click(arrow(container, 'right'))
    fireEvent.click(arrow(container, 'right'))
    expect(screen.getByText('martes 31 de marzo de 2026')).toBeInTheDocument()
  })

  it('la lista sin eventos dice "No hay eventos para el rango seleccionado."', () => {
    render(<CalendarContainer />)
    chooseView('Lista')

    expect(screen.getByText('No hay eventos para el rango seleccionado.')).toBeInTheDocument()
  })
})

// QA de agenda diaria: la vista diaria es el inicio tanto en móvil como en escritorio.
describe('CalendarContainer - vista inicial y preferencia', () => {
  const setPhone = (isPhone: boolean) => {
    window.matchMedia = jest.fn((query: string) => ({
      matches: isPhone && query.includes('max-width'),
      media: query,
      onchange: null,
      addListener: jest.fn(),
      removeListener: jest.fn(),
      addEventListener: jest.fn(),
      removeEventListener: jest.fn(),
      dispatchEvent: jest.fn()
    })) as unknown as typeof window.matchMedia
  }

  const pressedView = () =>
    ['Agenda del día', 'Día', 'Semana', 'Mes', 'Lista'].filter(
      (label) =>
        screen.queryByRole('button', { name: label })?.getAttribute('aria-pressed') === 'true'
    )

  beforeEach(() => {
    window.localStorage.clear()
    mockAppointments = []
    mockBlocks = []
    mockTotal = null
    mockUser.public_id = 'adm-1'
  })

  afterEach(() => {
    Reflect.deleteProperty(window, 'matchMedia')
    jest.useRealTimers()
  })

  it('en un telefono arranca en agenda diaria y conserva Lista como vista secundaria', () => {
    setPhone(true)
    render(<CalendarContainer />)
    expect(screen.getByRole('button', { name: 'Día' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.queryByRole('button', { name: 'Agenda del día' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Lista' })).not.toBeInTheDocument()
    expect(
      (screen.getByRole('combobox', { name: 'Otras vistas' }) as HTMLSelectElement).value
    ).toBe('')
    fireEvent.change(screen.getByRole('combobox', { name: 'Otras vistas' }), {
      target: { value: 'list' }
    })
    expect(screen.getByRole('status')).toHaveTextContent('Lista en móvil · 14 días')
    expect(screen.getByRole('button', { name: 'Ver solo este día' })).toBeInTheDocument()
  })

  it('permite las vistas secundarias en móvil y conserva el rango acotado de la lista', () => {
    setPhone(true)
    render(<CalendarContainer />)
    const select = screen.getByRole('combobox', { name: 'Otras vistas' })

    for (const view of ['day', 'list'] as const) {
      fireEvent.change(select, { target: { value: view } })
      expect((select as HTMLSelectElement).value).toBe(view)
      if (view === 'day') {
        expect(
          screen.getByRole('region', {
            name: 'Agenda diaria por profesional, desplazable horizontalmente'
          })
        ).toBeInTheDocument()
      } else {
        expect(
          screen.queryByRole('region', {
            name: 'Agenda diaria por profesional, desplazable horizontalmente'
          })
        ).not.toBeInTheDocument()
      }
    }

    fireEvent.change(select, { target: { value: 'list' } })
    fireEvent.click(screen.getByRole('button', { name: 'Ver solo este día' }))
    expect(screen.getByRole('status')).toHaveTextContent('Lista en móvil · 1 día')
    fireEvent.change(select, { target: { value: 'day' } })
    fireEvent.change(select, { target: { value: 'list' } })
    expect(screen.getByRole('status')).toHaveTextContent('Lista en móvil · 1 día')
    expect(window.localStorage.getItem('shifty.agenda.view:adm-1')).toBeNull()
  })

  it('Día en móvil abre la lista diaria y deja la grilla en Otras vistas', () => {
    setPhone(true)
    render(<CalendarContainer />)
    const dailyView = screen.getByRole('button', { name: 'Día' })
    const secondaryViews = screen.getByRole('combobox', { name: 'Otras vistas' })

    fireEvent.change(secondaryViews, { target: { value: 'day' } })
    expect(
      screen.getByRole('region', {
        name: 'Agenda diaria por profesional, desplazable horizontalmente'
      })
    ).toBeInTheDocument()

    fireEvent.click(dailyView)

    expect(dailyView).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByText('No hay turnos para esta fecha.')).toBeInTheDocument()
    expect(
      screen.queryByRole('region', {
        name: 'Agenda diaria por profesional, desplazable horizontalmente'
      })
    ).not.toBeInTheDocument()
  })

  it('describe el límite de resultados según la vista móvil activa', () => {
    setPhone(true)
    mockAppointments = [
      appointmentOf(
        'mobile-truncated',
        'Alma Móvil',
        '2026-09-21T13:00:00.000Z',
        '2026-09-21T13:30:00.000Z'
      )
    ]
    mockTotal = 5
    render(<CalendarContainer />)
    const select = screen.getByRole('combobox', { name: 'Otras vistas' })
    const status = () =>
      screen.getAllByRole('status').find((item) => item.textContent?.startsWith('Se muestran'))

    fireEvent.change(select, { target: { value: 'list' } })
    expect(status()).toHaveTextContent('de este rango.')
    expect(status()).toHaveTextContent('Ver solo este día')

    fireEvent.change(select, { target: { value: 'day' } })
    expect(status()).toHaveTextContent('de este día.')
    expect(status()).toHaveTextContent('revisar otros días')

    fireEvent.click(screen.getByRole('button', { name: 'Semana' }))
    expect(status()).toHaveTextContent('de esta semana.')
    expect(status()).toHaveTextContent('revisar otras semanas')

    fireEvent.click(screen.getByRole('button', { name: 'Mes' }))
    expect(status()).toHaveTextContent('de este mes.')
    expect(status()).toHaveTextContent('revisar otros meses')
  })

  it('en un telefono la lista secundaria muestra turnos del rango sin abrir la grilla', () => {
    jest.useFakeTimers({ now: new Date('2026-09-20T15:30:00.000Z') })
    setPhone(true)
    mockAppointments = [
      appointmentOf(
        'phone-list-1',
        'Alma Móvil',
        '2026-09-21T13:00:00.000Z',
        '2026-09-21T13:30:00.000Z'
      )
    ]

    render(<CalendarContainer />)
    fireEvent.change(screen.getByRole('combobox', { name: 'Otras vistas' }), {
      target: { value: 'list' }
    })

    expect(screen.getByText('Alma Móvil')).toBeInTheDocument()
    const card = within(eventCard('Alma Móvil'))
    expect(card.getByTestId('agenda-event-time')).toHaveTextContent(/10:00.*10:30/)
    expect(card.getByText('Corte · Ana Gomez')).toBeInTheDocument()
    expect(
      screen.queryByRole('region', {
        name: 'Agenda diaria por profesional, desplazable horizontalmente'
      })
    ).not.toBeInTheDocument()
  })

  // Review de #386 (2026-12-22): en el celular no hay hover y el estado solo
  // vivia en el `title` del icono; un turno que debe la seña se veia igual que
  // uno pendiente.
  it('en un telefono cada tarjeta dice en texto si esta pendiente o pendiente de pago', () => {
    jest.useFakeTimers({ now: new Date('2026-09-20T15:30:00.000Z') })
    setPhone(true)
    mockAppointments = [
      appointmentOf(
        'phone-pending',
        'Pia Pendiente',
        '2026-09-21T13:00:00.000Z',
        '2026-09-21T13:30:00.000Z',
        'pending'
      ),
      appointmentOf(
        'phone-deposit',
        'Sara Seña',
        '2026-09-21T14:00:00.000Z',
        '2026-09-21T14:30:00.000Z',
        'pending_payment'
      )
    ]

    render(<CalendarContainer />)
    fireEvent.change(screen.getByRole('combobox', { name: 'Otras vistas' }), {
      target: { value: 'list' }
    })

    expect(within(eventCard('Pia Pendiente')).getByTestId('agenda-event-status')).toHaveTextContent(
      /^Pendiente$/
    )
    expect(within(eventCard('Sara Seña')).getByTestId('agenda-event-status')).toHaveTextContent(
      /^Pendiente de pago$/
    )
  })

  it('en una pantalla grande arranca en agenda diaria', () => {
    setPhone(false)
    render(<CalendarContainer />)
    expect(pressedView()).toEqual(['Agenda del día'])
  })

  it('recuerda la vista elegida al volver a la agenda', () => {
    setPhone(false)
    const { unmount } = render(<CalendarContainer />)
    chooseView('Semana')
    unmount()

    render(<CalendarContainer />)
    expect(pressedView()).toEqual(['Semana'])
  })

  it('la preferencia es de cada usuario', () => {
    setPhone(false)
    const { unmount } = render(<CalendarContainer />)
    chooseView('Mes')
    unmount()

    setPhone(false)
    mockUser.public_id = 'otro-usuario'
    render(<CalendarContainer />)
    expect(pressedView()).toEqual(['Agenda del día'])
  })

  it('la selección móvil no cambia la preferencia de escritorio guardada', () => {
    window.localStorage.setItem('shifty.agenda.view:adm-1', 'week')
    setPhone(true)
    const { unmount } = render(<CalendarContainer />)
    expect(screen.getByRole('button', { name: 'Día' })).toHaveAttribute('aria-pressed', 'true')
    fireEvent.click(screen.getByRole('button', { name: 'Mes' }))
    expect(window.localStorage.getItem('shifty.agenda.view:adm-1')).toBe('week')
    unmount()

    setPhone(false)
    render(<CalendarContainer />)
    expect(pressedView()).toEqual(['Semana'])
  })

  it('sin almacenamiento disponible, la agenda funciona igual', () => {
    setPhone(false)
    const getItem = jest.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('SecurityError')
    })
    const setItem = jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('QuotaExceededError')
    })
    try {
      render(<CalendarContainer />)
      chooseView('Lista')
      expect(pressedView()).toEqual(['Lista'])
    } finally {
      getItem.mockRestore()
      setItem.mockRestore()
    }
  })
})

describe('CalendarContainer - agenda diaria de entrada', () => {
  beforeEach(() => {
    jest.useFakeTimers({ now: new Date('2026-09-20T15:30:00.000Z') })
    window.localStorage.clear()
    mockAgendaRanges = []
    mockBlocks = []
    mockAppointments = [
      appointmentOf(
        'daily-1',
        'Alma Mañana',
        '2026-09-21T13:00:00.000Z',
        '2026-09-21T13:30:00.000Z'
      )
    ]
  })

  afterEach(() => {
    jest.useRealTimers()
  })

  it('abre la agenda diaria y al elegir Mañana consulta solamente esa fecha', () => {
    render(<CalendarContainer />)

    const dailyView = screen.getByRole('button', { name: 'Agenda del día' })
    expect(dailyView).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Hoy' })).toHaveAttribute('aria-pressed', 'true')

    fireEvent.click(screen.getByRole('button', { name: 'Mañana' }))

    expect(screen.getByText('Alma Mañana')).toBeInTheDocument()
    expect(mockAgendaRanges.at(-1)).toEqual(['2026-09-21', '2026-09-21'])
  })

  it('permite elegir otra fecha con un control accesible y vuelve a consultar un solo día', () => {
    render(<CalendarContainer />)

    const datePicker = screen.getByLabelText(/Otra fecha/)
    fireEvent.change(datePicker, { target: { value: '2026-09-22' } })

    expect(screen.getAllByText('martes 22 de septiembre de 2026')).toHaveLength(1)
    expect(mockAgendaRanges.at(-1)).toEqual(['2026-09-22', '2026-09-22'])
  })

  it('actualiza Hoy y Mañana al volver a la pestaña sin mover una fecha elegida', () => {
    render(<CalendarContainer />)
    const datePicker = screen.getByLabelText(/Otra fecha/) as HTMLInputElement
    fireEvent.change(datePicker, { target: { value: '2026-09-24' } })

    jest.setSystemTime(new Date('2026-09-21T03:15:00.000Z'))
    act(() => {
      window.dispatchEvent(new Event('focus'))
    })

    expect(datePicker.value).toBe('2026-09-24')
    expect(screen.getByRole('button', { name: 'Hoy' })).toHaveAttribute('aria-pressed', 'false')

    fireEvent.click(screen.getByRole('button', { name: 'Mañana' }))
    expect(datePicker.value).toBe('2026-09-22')
    fireEvent.click(screen.getByRole('button', { name: 'Hoy' }))
    expect(datePicker.value).toBe('2026-09-21')
    expect(screen.getByRole('button', { name: 'Hoy' })).toHaveAttribute('aria-pressed', 'true')
  })
})
