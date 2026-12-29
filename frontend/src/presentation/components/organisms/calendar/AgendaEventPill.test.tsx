import type { ReactNode } from 'react'

import { fireEvent, render, screen, within } from '@testing-library/react'

import { AgendaEventPill } from './AgendaEventPill'
import { colors2000s, orangeCtaGradient } from '../../../../theme/colors'
import type { UnifiedCalendarEvent } from '../../../lib/calendarEvents'

// 2026-09-30: la pastilla de un evento salio de CalendarContainer (F11c-08).
// Las acciones llegan armadas por el contenedor en el slot `actions`.

const appointment: UnifiedCalendarEvent = {
  id: 'apt-1',
  type: 'appointment',
  staffId: 'st-1',
  staffName: 'Ana Gomez',
  title: 'Carla Ruiz',
  subtitle: 'Corte',
  startsAt: new Date('2026-09-15T13:00:00Z'),
  endsAt: new Date('2026-09-15T13:30:00Z'),
  status: 'confirmed',
  clientPhone: null,
  clientHasEmail: true,
  serviceId: 'svc-1'
}

const block: UnifiedCalendarEvent = {
  id: 'blk-1',
  type: 'block',
  staffId: 'st-1',
  staffName: 'Ana Gomez',
  title: 'Almuerzo',
  subtitle: 'Bloqueo de agenda',
  startsAt: new Date('2026-09-15T15:00:00Z'),
  endsAt: new Date('2026-09-15T16:00:00Z'),
  status: 'blocked'
}

/**
 * Texto que se ve en pantalla: ni el elemento ni sus ancestros lo ocultan
 * (`hidden`, `sr-only`, `aria-hidden`, `display: none`). jsdom no aplica
 * Tailwind, asi que se miran las clases que esconden.
 */
const expectShownOnScreen = (element: HTMLElement) => {
  for (let node: HTMLElement | null = element; node; node = node.parentElement) {
    expect(node.hidden).toBe(false)
    expect(node.getAttribute('aria-hidden')).not.toBe('true')
    expect(node.classList.contains('sr-only')).toBe(false)
    expect(node.classList.contains('hidden')).toBe(false)
    expect(node.style.display).not.toBe('none')
  }
}

describe('AgendaEventPill', () => {
  it('muestra el estado accesible, el turno y el slot de acciones', () => {
    render(
      <AgendaEventPill event={appointment} actions={<button type="button">Confirmar</button>} />
    )
    // QA 2026-10-02: el estado salia crudo ('CONFIRMED' con uppercase).
    expectShownOnScreen(screen.getByText('Confirmado'))
    expect(screen.getByText('Carla Ruiz')).toBeInTheDocument()
    expect(screen.getByText('Corte · Ana Gomez')).toBeInTheDocument()
    expect(screen.getByTestId('agenda-event-time')).toHaveTextContent(/10:00.*10:30/)
    expect(screen.getByRole('button', { name: 'Confirmar' })).toBeInTheDocument()
    const card = screen.getByText('Carla Ruiz').closest('article')
    if (!card) throw new Error('Falta la tarjeta del turno')
    expect(card.style.getPropertyValue('--agenda-status-background')).toBe(
      colors2000s.appointmentStatus.confirmed.background
    )
    expect(card).toHaveClass('bg-white', 'md:bg-[var(--agenda-status-background)]')
  })

  it('rotula un bloqueo como Bloqueo en la version compacta', () => {
    render(<AgendaEventPill event={block} compact actions={null} />)
    expect(screen.getByText('Bloqueo de agenda')).toBeInTheDocument()
    expect(screen.getByText('Almuerzo')).toBeInTheDocument()
    const card = screen.getByText('Almuerzo').closest('article')
    if (!card) throw new Error('Falta la tarjeta del bloqueo')
    expect(card.style.getPropertyValue('--agenda-status-background')).toBe(
      colors2000s.surface.white
    )
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })
})

describe('AgendaEventPill: adicionales', () => {
  it('muestra los adicionales del turno como "Strass x6"', () => {
    render(
      <AgendaEventPill
        event={{ ...appointment, addonsLabel: 'Strass x6, Diseño x1' }}
        actions={null}
      />
    )
    expect(screen.getByText('+ Strass x6, Diseño x1')).toBeInTheDocument()
  })

  it('sin adicionales no agrega la linea', () => {
    render(<AgendaEventPill event={appointment} actions={null} />)
    expect(screen.queryByText(/^\+ /)).not.toBeInTheDocument()
  })
})

describe('AgendaEventPill: detalle', () => {
  it('integra el acceso al detalle en una franja naranja solo para la fila diaria móvil', () => {
    render(
      <AgendaEventPill
        event={appointment}
        actions={null}
        interactiveRow
        mobileDailyRow
        onViewDetails={jest.fn()}
      />
    )

    const row = screen.getByTestId('agenda-event-row-action')
    expect(row.querySelector('.sr-only')).toHaveTextContent('Ver turno')
    expect(row.querySelectorAll('[data-testid="agenda-event-detail-strip"]')).toHaveLength(1)
    const strip = row.querySelector('[data-testid="agenda-event-detail-strip"]')
    expect(strip).toHaveClass('w-9')
    expect(strip?.getAttribute('aria-hidden')).toBe('true')
    expect(strip?.querySelector('svg')).toHaveClass('text-white')
    expect(strip?.getAttribute('style')).toContain(orangeCtaGradient)
    expect(row.querySelector('button, a, [role="button"]')).toBeNull()
  })

  it.each(['Enter', ' '])('keeps the daily row as one keyboard action (%s)', (key) => {
    const onViewDetails = jest.fn()
    render(
      <AgendaEventPill
        event={appointment}
        actions={null}
        interactiveRow
        mobileDailyRow
        onViewDetails={onViewDetails}
      />
    )

    const row = screen.getByTestId('agenda-event-row-action')
    expect(row).toHaveAttribute('tabindex', '0')
    fireEvent.keyDown(row, { key })
    expect(onViewDetails).toHaveBeenCalledTimes(1)
    expect(onViewDetails).toHaveBeenCalledWith(appointment)
  })

  it('no muestra la franja cuando la fila no abre detalle ni altera el modo no diario', () => {
    const { rerender } = render(
      <AgendaEventPill event={appointment} actions={null} interactiveRow mobileDailyRow />
    )
    expect(screen.queryByTestId('agenda-event-detail-strip')).not.toBeInTheDocument()
    rerender(
      <AgendaEventPill
        event={appointment}
        actions={null}
        interactiveRow
        onViewDetails={jest.fn()}
      />
    )
    expect(screen.queryByTestId('agenda-event-detail-strip')).not.toBeInTheDocument()
  })

  it('abre el detalle real del turno desde una acción accesible', () => {
    const onViewDetails = jest.fn()
    render(<AgendaEventPill event={appointment} actions={null} onViewDetails={onViewDetails} />)

    screen.getByRole('button', { name: 'Ver turno' }).click()

    expect(onViewDetails).toHaveBeenCalledWith(appointment)
  })
})

// Review de #386 (2026-12-22): "Pendiente" y "Pendiente de pago" usaban el
// mismo reloj y fondos casi iguales, y el estado solo vivia en el `title` del
// icono. En el celular no hay hover: quien atiende no veia si faltaba la seña.
describe('AgendaEventPill: estado visible sin depender del color', () => {
  const statusOf = (status: string, compact: boolean) => {
    const { unmount } = render(
      <AgendaEventPill event={{ ...appointment, status }} compact={compact} actions={null} />
    )
    const badge = screen.getByTestId('agenda-event-status')
    const result = {
      text: badge.textContent,
      icon: badge.querySelector('svg')?.getAttribute('class') ?? ''
    }
    expectShownOnScreen(badge)
    expect(badge).not.toHaveAttribute('title')
    unmount()
    return result
  }

  it.each([
    ['escritorio', false],
    ['mes y móvil', true]
  ])('distingue pendiente de pendiente de pago con texto e icono propios (%s)', (_, compact) => {
    const pending = statusOf('pending', compact)
    const pendingPayment = statusOf('pending_payment', compact)
    expect(pending.text).toBe('Pendiente')
    expect(pendingPayment.text).toBe('Pendiente de pago')
    expect(pendingPayment.icon).toContain('lucide-banknote')
    expect(pending.icon).not.toBe(pendingPayment.icon)
  })

  it.each([
    ['escritorio', false],
    ['mes y móvil', true]
  ])('distingue confirmado de completado con texto e icono propios (%s)', (_, compact) => {
    const confirmed = statusOf('confirmed', compact)
    const completed = statusOf('completed', compact)
    expect(confirmed.text).toBe('Confirmado')
    expect(completed.text).toBe('Completado')
    expect(confirmed.icon).not.toBe(completed.icon)
  })

  it('un bloqueo no muestra rotulo de estado de turno', () => {
    render(<AgendaEventPill event={block} actions={null} />)
    expect(screen.queryByTestId('agenda-event-status')).not.toBeInTheDocument()
  })
})

// Review de #386 (2026-12-22): a 1280x900 la tarjeta del mes medía 89 px y la
// columna fija de hora (5rem + gap) dejaba 0 px al cliente y al servicio.
describe('AgendaEventPill: vista mes compacta', () => {
  /** La columna fija de hora de 5rem que dejaba 0 px al contenido en el mes. */
  const hasFixedTimeColumn = (card: Element) =>
    Array.from(card.querySelectorAll('*')).some((node) => {
      const classes = node.getAttribute('class')?.split(/\s+/) ?? []
      return (
        classes.includes('grid-cols-[4rem_minmax(0,1fr)]') ||
        classes.includes('sm:grid-cols-[5rem_minmax(0,1fr)]')
      )
    })

  const compactCard = (event: UnifiedCalendarEvent, actions: ReactNode = null) => {
    render(<AgendaEventPill event={event} compact actions={actions} />)
    const card = screen.getByText(event.title).closest('article')
    if (!card) throw new Error('Falta la tarjeta')
    return card
  }

  it('usa una sola columna, sin la columna fija de hora', () => {
    const card = compactCard(appointment)
    expect(hasFixedTimeColumn(card)).toBe(false)
    expect(card).toHaveClass('p-2')
    const time = within(card).getByTestId('agenda-event-time')
    expect(time).toHaveTextContent(/10:00\s*–\s*10:30/)
    expect(within(card).getByText('Carla Ruiz')).toHaveClass('md:line-clamp-2', 'break-words')
    expect(within(card).getByText('Corte')).toHaveClass('md:line-clamp-2', 'break-words')
    expect(within(card).getByText('Ana Gomez')).toBeInTheDocument()
  })

  it('allows long mobile content to grow without clamping or nested controls', () => {
    const longAppointment = {
      ...appointment,
      title: 'Client with a very long full name',
      subtitle: 'Extended service description',
      staffName: 'Professional with a long full name'
    }
    render(
      <AgendaEventPill
        event={longAppointment}
        actions={null}
        interactiveRow
        onViewDetails={jest.fn()}
        showActions={false}
      />
    )
    const row = screen.getByTestId('agenda-event-row-action')
    expect(row.querySelector('button, a, [role="button"]')).toBeNull()
    expect(screen.getByText(longAppointment.title)).not.toHaveClass('truncate', 'line-clamp-2')
    expect(
      screen.getByText(`${longAppointment.subtitle} · ${longAppointment.staffName}`)
    ).not.toHaveClass('truncate', 'line-clamp-2')
    expect(
      screen.getByText(`${longAppointment.subtitle} · ${longAppointment.staffName}`)
    ).not.toHaveClass('truncate', 'line-clamp-1')
  })

  it('la tarjeta cancelada y su fila de acciones envuelven dentro de la celda', () => {
    const card = compactCard(
      { ...appointment, status: 'cancelled' },
      <a href="https://wa.me/1" aria-label="Invitar a volver">
        wa
      </a>
    )
    expectShownOnScreen(within(card).getByText('Cancelado'))
    expect(hasFixedTimeColumn(card)).toBe(false)
    const actions = within(card).getByTestId('agenda-event-actions')
    expect(actions).toHaveClass('flex-wrap', 'min-w-0')
    expect(within(actions).getByRole('link', { name: 'Invitar a volver' })).toBeInTheDocument()
  })

  // Review de #386/#387 (2026-12-22): "Ver turno" con px-4 medía unos 72 px de
  // contenido minimo en una tarjeta de unos 74 px a 1280.
  it('"Ver turno" usa el boton compacto sin perder el objetivo tactil', () => {
    render(<AgendaEventPill event={appointment} compact actions={null} onViewDetails={jest.fn()} />)
    const button = screen.getByRole('button', { name: 'Ver turno' })
    expect(button).toHaveClass('min-h-12', 'px-2', 'text-xs')
    expect(button).not.toHaveClass('px-4')
  })

  it('lista y semana conservan la columna de hora', () => {
    render(<AgendaEventPill event={appointment} actions={null} />)
    const card = screen.getByText('Carla Ruiz').closest('article')
    if (!card) throw new Error('Falta la tarjeta')
    expect(hasFixedTimeColumn(card)).toBe(true)
  })

  it('da ancho completo a estado y acciones en tarjetas no diarias', () => {
    render(
      <AgendaEventPill event={appointment} actions={<button type="button">Reprogramar</button>} />
    )

    expect(screen.getByTestId('agenda-event-status-row')).toHaveClass('col-span-2')
    const actionRow = screen.getByTestId('agenda-event-actions').parentElement
    expect(actionRow).toHaveClass('col-span-2')
    expect(screen.getByTestId('agenda-event-actions')).toHaveClass('whitespace-nowrap')
  })

  it('conserva estado y acciones en la columna de datos de la fila diaria', () => {
    render(
      <AgendaEventPill
        event={appointment}
        interactiveRow
        onViewDetails={jest.fn()}
        actions={<button type="button">Reprogramar</button>}
      />
    )

    expect(screen.getByTestId('agenda-event-status-row')).not.toHaveClass('col-span-2')
    expect(screen.getByTestId('agenda-event-actions').parentElement).not.toHaveClass('col-span-2')
  })
})

describe('AgendaEventPill: columna horaria', () => {
  it('centra el horario y no muestra la etiqueta de próximo turno en una cita normal', () => {
    render(<AgendaEventPill event={appointment} actions={null} />)

    const timeColumn = screen.getByTestId('agenda-event-time-column')
    expect(timeColumn).toHaveClass('justify-center')
    expect(within(timeColumn).queryByText('Próximo')).not.toBeInTheDocument()
  })

  it('mantiene Próximo debajo del horario y dentro de la columna izquierda', () => {
    render(<AgendaEventPill event={appointment} isNext actions={null} />)

    const timeColumn = screen.getByTestId('agenda-event-time-column')
    expect(timeColumn).toHaveClass('justify-start')
    expect(within(timeColumn).getByText('Próximo')).toBeInTheDocument()
  })

  it('no reserva una fila de acciones vacía para un bloqueo', () => {
    render(<AgendaEventPill event={block} actions={null} onViewDetails={jest.fn()} />)

    expect(screen.queryByTestId('agenda-event-actions')).not.toBeInTheDocument()
  })
})

describe('AgendaEventPill: estado de cobro', () => {
  it.each([
    ['pending', 'Cobro pendiente', 'pending'],
    ['rejected', 'Cobro rechazado', 'pending'],
    ['approved', 'Cobro acreditado', 'paid'],
    ['manual_confirmed', 'Cobro registrado', 'paid'],
    ['refunded', 'Cobro reembolsado', 'refunded'],
    ['expired', 'Cobro vencido', 'unpaid']
  ] as const)('distingue el estado real del cobro: %s', (paymentStatus, label, calculationKind) => {
    render(
      <AgendaEventPill
        event={{
          ...appointment,
          charge: { paymentStatus, calculationKind }
        }}
        actions={null}
      />
    )

    expect(screen.getByTestId('agenda-event-charge-status')).toHaveTextContent(label)
    expect(screen.getByTestId('agenda-event-charge-status')).not.toHaveTextContent('Seña')
    expect(screen.getByTestId('agenda-event-status')).toHaveTextContent('Confirmado')
    expect(screen.getByTestId('agenda-event-status')).not.toHaveTextContent('Turno:')
  })

  it('omite el estado de cobro si no hay un pago actual ni proyección autorizada', () => {
    const { rerender } = render(
      <AgendaEventPill
        event={{ ...appointment, charge: { paymentStatus: null, calculationKind: 'unpaid' } }}
        actions={null}
      />
    )

    expect(screen.queryByTestId('agenda-event-charge-status')).not.toBeInTheDocument()
    rerender(<AgendaEventPill event={appointment} actions={null} />)
    expect(screen.queryByTestId('agenda-event-charge-status')).not.toBeInTheDocument()
  })
})
