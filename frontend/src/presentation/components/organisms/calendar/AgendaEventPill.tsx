import React from 'react'

import { Ban, Check, CheckCheck, CircleHelp, Clock3, UserRoundX, X } from 'lucide-react'

import { formatArgentinaTime } from '@shared/utils/argentinaTime'

import { buttonStyles2000s, colors2000s } from '../../../../theme/colors'
import { statusStyle } from '../../../lib/appointmentStatusStyle'
import { bookingStatusLabel } from '../../../lib/bookingStatusLabel'
import { toInstantIso, type UnifiedCalendarEvent } from '../../../lib/calendarEvents'

interface AgendaEventPillProps {
  event: UnifiedCalendarEvent
  compact?: boolean
  /** Acciones y WhatsApp del turno, ya armados por el contenedor. */
  actions: React.ReactNode
  onViewDetails?: (event: UnifiedCalendarEvent) => void
  showActions?: boolean
}

const statusIcon = (status: string) => {
  switch (status) {
    case 'confirmed':
      return Check
    case 'pending':
    case 'pending_payment':
      return Clock3
    case 'cancelled':
      return X
    case 'completed':
      return CheckCheck
    case 'absent':
      return UserRoundX
    case 'expired':
      return Ban
    default:
      return CircleHelp
  }
}

/**
 * Pastilla de un evento en las vistas semana, mes y lista (F11c-08). Solo
 * pinta; que acciones ofrece lo decide `CalendarContainer`.
 */
export const AgendaEventPill: React.FC<AgendaEventPillProps> = ({
  event,
  compact = false,
  actions,
  onViewDetails,
  showActions = true
}) => {
  const style =
    event.type === 'block'
      ? {
          accent: colors2000s.status.warning.accent,
          background: colors2000s.surface.white,
          text: colors2000s.status.warning.text
        }
      : statusStyle(event.status)
  const Icon = event.type === 'block' ? null : statusIcon(event.status)
  const statusLabel = event.type === 'block' ? 'Bloqueo' : bookingStatusLabel(event.status)

  return (
    <article
      className={`relative min-w-0 rounded-[8px] border ${compact ? 'p-3' : 'p-4'}`}
      style={{
        background: style.background,
        borderColor: style.accent,
        boxShadow: '0 3px 6px rgba(0,0,0,0.05)'
      }}
    >
      <div className="grid min-w-0 grid-cols-[5rem_minmax(0,1fr)] gap-3">
        <div className="min-w-0 border-r pr-2" style={{ borderColor: `${style.accent}55` }}>
          <p
            className="break-words text-lg font-black leading-tight sm:text-xl"
            style={{ color: style.text }}
          >
            {formatArgentinaTime(toInstantIso(event.startsAt))}
          </p>
          <p className="mt-1 break-words text-sm font-bold" style={{ color: style.text }}>
            {formatArgentinaTime(toInstantIso(event.endsAt))}
          </p>
        </div>
        <div className="min-w-0">
          <div className="flex min-w-0 items-start justify-between gap-2">
            <p
              className="min-w-0 break-words text-xl font-black leading-tight"
              style={{ color: colors2000s.text.primary }}
            >
              {event.title}
            </p>
            {Icon && (
              <span
                role="img"
                aria-label={statusLabel}
                title={statusLabel}
                className="flex-shrink-0"
              >
                <Icon aria-hidden="true" size={22} style={{ color: style.text }} />
              </span>
            )}
          </div>
          <p
            className="mt-1 break-words text-base font-bold"
            style={{ color: colors2000s.text.primary }}
          >
            {event.subtitle}
          </p>
          <p
            className="mt-1 break-words text-base font-semibold"
            style={{ color: colors2000s.text.secondary }}
          >
            {event.staffName}
          </p>
          {event.type !== 'block' && event.addonsLabel && (
            <p
              className="mt-1 break-words text-base font-bold"
              style={{ color: colors2000s.text.secondary }}
            >
              + {event.addonsLabel}
            </p>
          )}
        </div>
      </div>
      {(onViewDetails || (showActions && actions)) && (
        <div className="mt-3 flex min-w-0 flex-wrap items-center gap-2">
          {onViewDetails && event.type !== 'block' && (
            <button
              type="button"
              onClick={() => onViewDetails(event)}
              className="min-h-12 px-4 py-2 text-sm font-black focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#202020]"
              style={buttonStyles2000s.default}
            >
              Ver turno
            </button>
          )}
          {showActions && actions}
        </div>
      )}
    </article>
  )
}
