import React from 'react'

import { formatArgentinaTime } from '@shared/utils/argentinaTime'

import { colors2000s } from '../../../../theme/colors'
import { bookingStatusLabel } from '../../../lib/bookingStatusLabel'
import { toInstantIso, type UnifiedCalendarEvent } from '../../../lib/calendarEvents'

interface AgendaDailyListProps {
  dateLabel: string
  now: Date
  events: readonly UnifiedCalendarEvent[]
  renderEvent: (event: UnifiedCalendarEvent) => React.ReactNode
}

const NEXT_BOOKING_STATUSES = new Set(['pending', 'pending_payment', 'confirmed'])

const isAppointmentRecord = (event: UnifiedCalendarEvent): boolean => event.type !== 'block'

export const AgendaDailyList: React.FC<AgendaDailyListProps> = ({
  dateLabel,
  now,
  events,
  renderEvent
}) => {
  const sortedEvents = [...events].sort(
    (left, right) => left.startsAt.getTime() - right.startsAt.getTime()
  )
  const appointmentEvents = sortedEvents.filter(isAppointmentRecord)
  const attendedEvents = appointmentEvents.filter(
    (event) => event.type === 'appointment' && event.status === 'completed'
  )
  const visibleEvents = sortedEvents.filter(
    (event) => event.type === 'block' || event.type === 'absence' || event.status !== 'completed'
  )
  const nextAppointment = appointmentEvents.find(
    (event) =>
      event.type === 'appointment' &&
      NEXT_BOOKING_STATUSES.has(event.status) &&
      event.startsAt.getTime() > now.getTime()
  )

  return (
    <section aria-labelledby="agenda-daily-heading" className="min-w-0 space-y-4">
      <div
        className="rounded-[8px] border p-4 sm:p-5"
        style={{ background: 'white', borderColor: colors2000s.border.light }}
      >
        <h3
          id="agenda-daily-heading"
          tabIndex={-1}
          data-agenda-detail-focus-heading=""
          className="break-words text-xl font-black focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)] sm:text-2xl"
          style={{ color: colors2000s.text.primary }}
        >
          {dateLabel}
        </h3>
        <p className="mt-2 text-base font-bold" style={{ color: colors2000s.text.secondary }}>
          Turnos registrados: {appointmentEvents.length}
        </p>
        <p
          className="mt-2 break-words text-base font-bold"
          role="status"
          style={{ color: colors2000s.text.primary }}
        >
          {nextAppointment
            ? `Próximo: ${formatArgentinaTime(toInstantIso(nextAppointment.startsAt))} · ${nextAppointment.title} · ${bookingStatusLabel(nextAppointment.status)}`
            : 'No hay próximos turnos para esta fecha.'}
        </p>
      </div>

      {visibleEvents.length > 0 && (
        <ol className="m-0 grid min-w-0 list-none gap-3 p-0">
          {visibleEvents.map((event) => (
            <li key={`${event.type}-${event.id}`} className="min-w-0">
              {renderEvent(event)}
            </li>
          ))}
        </ol>
      )}

      {visibleEvents.length === 0 && attendedEvents.length === 0 && (
        <p
          className="rounded-[8px] border p-5 text-base font-bold"
          style={{
            background: 'white',
            borderColor: colors2000s.border.light,
            color: colors2000s.text.secondary
          }}
        >
          No hay turnos para esta fecha.
        </p>
      )}

      {attendedEvents.length > 0 && (
        <details
          className="rounded-[8px] border p-4"
          style={{ background: 'white', borderColor: colors2000s.border.light }}
        >
          <summary
            data-agenda-detail-focus-fallback=""
            className="min-h-12 cursor-pointer py-3 text-base font-black focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
            style={{ color: colors2000s.text.primary }}
          >
            Atendidos ({attendedEvents.length})
          </summary>
          <ol className="m-0 grid min-w-0 list-none gap-3 p-0">
            {attendedEvents.map((event) => (
              <li key={`${event.type}-${event.id}`} className="min-w-0">
                {renderEvent(event)}
              </li>
            ))}
          </ol>
        </details>
      )}
    </section>
  )
}
