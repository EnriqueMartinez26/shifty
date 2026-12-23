import type { ReactNode } from 'react'

import { render, screen, within } from '@testing-library/react'

import { AgendaEventPill } from './AgendaEventPill'
import { colors2000s } from '../../../../theme/colors'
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
    expect(screen.getByText('Corte')).toBeInTheDocument()
    expect(screen.getByText('10:00')).toBeInTheDocument()
    expect(screen.getByText('10:30')).toBeInTheDocument()
    expect(screen.getByText('Ana Gomez')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Confirmar' })).toBeInTheDocument()
  })

  it('rotula un bloqueo como Bloqueo en la version compacta', () => {
    render(<AgendaEventPill event={block} compact actions={null} />)
    expect(screen.getByText('Bloqueo de agenda')).toBeInTheDocument()
    expect(screen.getByText('Almuerzo')).toBeInTheDocument()
    const card = screen.getByText('Almuerzo').closest('article')
    if (!card) throw new Error('Falta la tarjeta del bloqueo')
    const whiteSurface = document.createElement('div')
    whiteSurface.style.background = colors2000s.surface.white
    expect(card.style.background).toBe(whiteSurface.style.background)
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
    Array.from(card.querySelectorAll('*')).some((node) =>
      node.getAttribute('class')?.split(/\s+/).includes('grid-cols-[5rem_minmax(0,1fr)]')
    )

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
    expect(within(time).getByText('10:00')).toHaveClass('whitespace-nowrap')
    expect(within(time).getByText('10:30')).toHaveClass('whitespace-nowrap')
    expect(within(card).getByText('Carla Ruiz')).toHaveClass('line-clamp-2', 'break-words')
    expect(within(card).getByText('Corte')).toHaveClass('line-clamp-2', 'break-words')
    expect(within(card).getByText('Ana Gomez')).toBeInTheDocument()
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
})
