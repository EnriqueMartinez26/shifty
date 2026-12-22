import { render, screen } from '@testing-library/react'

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
  subtitle: 'Bloqueo',
  startsAt: new Date('2026-09-15T15:00:00Z'),
  endsAt: new Date('2026-09-15T16:00:00Z'),
  status: 'blocked'
}

describe('AgendaEventPill', () => {
  it('muestra el estado accesible, el turno y el slot de acciones', () => {
    render(
      <AgendaEventPill event={appointment} actions={<button type="button">Confirmar</button>} />
    )
    // QA 2026-10-02: el estado salia crudo ('CONFIRMED' con uppercase).
    expect(screen.getByRole('img', { name: 'Confirmado' })).toBeInTheDocument()
    expect(screen.getByText('Carla Ruiz')).toBeInTheDocument()
    expect(screen.getByText('Corte')).toBeInTheDocument()
    expect(screen.getByText('10:00')).toBeInTheDocument()
    expect(screen.getByText('10:30')).toBeInTheDocument()
    expect(screen.getByText('Ana Gomez')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Confirmar' })).toBeInTheDocument()
  })

  it('rotula un bloqueo como Bloqueo en la version compacta', () => {
    render(<AgendaEventPill event={block} compact actions={null} />)
    expect(screen.getByText('Bloqueo')).toBeInTheDocument()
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
