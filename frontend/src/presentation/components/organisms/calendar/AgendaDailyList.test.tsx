import { fireEvent, render, screen } from '@testing-library/react'

import { AgendaDailyList } from './AgendaDailyList'
import type { UnifiedCalendarEvent } from '../../../lib/calendarEvents'

const appointment = (
  id: string,
  title: string,
  startsAt: string,
  status = 'confirmed'
): UnifiedCalendarEvent => ({
  id,
  type: 'appointment',
  staffId: 'staff-' + id,
  staffName: 'Ana Gomez',
  title,
  subtitle: 'Corte',
  startsAt: new Date(startsAt),
  endsAt: new Date(new Date(startsAt).getTime() + 30 * 60_000),
  status,
  clientPhone: null,
  clientHasEmail: true,
  serviceId: 'svc-1'
})

const block: UnifiedCalendarEvent = {
  id: 'block-1',
  type: 'block',
  staffId: 'staff-1',
  staffName: 'Ana Gomez',
  title: 'Almuerzo',
  subtitle: 'Bloqueo de agenda',
  startsAt: new Date('2026-09-20T19:00:00.000Z'),
  endsAt: new Date('2026-09-20T20:00:00.000Z'),
  status: 'blocked'
}

const renderEvent = (event: UnifiedCalendarEvent) => (
  <article>
    <span>{event.title}</span>
    <span>{event.status}</span>
  </article>
)

describe('AgendaDailyList', () => {
  it('counts only appointment records and chooses the next future valid booking', () => {
    render(
      <AgendaDailyList
        dateLabel="domingo 20 de septiembre de 2026"
        now={new Date('2026-09-20T15:30:00.000Z')}
        events={[
          appointment('cancelled', 'Carla Cancelada', '2026-09-20T16:00:00.000Z', 'cancelled'),
          appointment('confirmed', 'Alba Confirmada', '2026-09-20T17:00:00.000Z'),
          appointment('completed', 'Luis Atendido', '2026-09-20T18:00:00.000Z', 'completed'),
          block
        ]}
        renderEvent={renderEvent}
      />
    )

    expect(screen.getByText('Turnos registrados: 3')).toBeInTheDocument()
    expect(screen.getByText('Próximo: 14:00 · Alba Confirmada · Confirmado')).toBeInTheDocument()
    expect(screen.getByText('Carla Cancelada')).toBeInTheDocument()
    expect(screen.getByText('cancelled')).toBeInTheDocument()
  })

  it('keeps completed appointments in a collapsed section with a count', () => {
    render(
      <AgendaDailyList
        dateLabel="domingo 20 de septiembre de 2026"
        now={new Date('2026-09-20T20:00:00.000Z')}
        events={[
          appointment('completed', 'Luis Atendido', '2026-09-20T18:00:00.000Z', 'completed')
        ]}
        renderEvent={renderEvent}
      />
    )

    const summary = screen.getByText('Atendidos (1)')
    const section = summary.closest('details')
    expect(section).not.toHaveAttribute('open')
    expect(screen.queryByText('No hay turnos para esta fecha.')).not.toBeInTheDocument()
    fireEvent.click(summary)
    expect(section).toHaveAttribute('open')
    expect(screen.getByText('Luis Atendido')).toBeInTheDocument()
  })

  it('does not invent a next booking from cancelled or unknown statuses', () => {
    render(
      <AgendaDailyList
        dateLabel="domingo 20 de septiembre de 2026"
        now={new Date('2026-09-20T15:30:00.000Z')}
        events={[
          appointment('cancelled', 'Carla Cancelada', '2026-09-20T16:00:00.000Z', 'cancelled'),
          appointment(
            'future-unknown',
            'Nora Nuevo Estado',
            '2026-09-20T17:00:00.000Z',
            'awaiting_review'
          )
        ]}
        renderEvent={renderEvent}
      />
    )

    expect(screen.getByText('No hay próximos turnos para esta fecha.')).toBeInTheDocument()
    expect(screen.getByText('Nora Nuevo Estado')).toBeInTheDocument()
    expect(screen.getByText('awaiting_review')).toBeInTheDocument()
  })
})
