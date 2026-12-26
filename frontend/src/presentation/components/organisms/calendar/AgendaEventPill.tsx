import React from 'react'

import { Ban, Banknote, Check, CheckCheck, CircleHelp, Clock3, UserRoundX, X } from 'lucide-react'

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

type CardStyle = ReturnType<typeof statusStyle>

/**
 * Un icono propio por estado. "Pendiente" y "Pendiente de pago" compartian el
 * reloj y fondos casi iguales (review de #386, 2026-12-22): el icono y el
 * rotulo visible de `StatusBadge` dicen el estado sin depender del color ni
 * del hover, que en el celular no existe.
 */
const statusIcon = (status: string) => {
  switch (status) {
    case 'confirmed':
      return Check
    case 'pending':
      return Clock3
    case 'pending_payment':
      return Banknote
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

interface StatusBadgeProps {
  status: string
  style: CardStyle
  compact: boolean
}

const StatusBadge: React.FC<StatusBadgeProps> = ({ status, style, compact }) => {
  const Icon = statusIcon(status)
  return (
    // En el mes la tarjeta deja unos 90 px: sin borde ni relleno el rotulo entra
    // entero ("Confirmado", "Completado") y "Pendiente de pago" corta por palabra.
    <p
      data-testid="agenda-event-status"
      className={`inline-flex max-w-full items-center gap-1 font-black leading-tight ${
        compact ? 'text-[11px]' : 'rounded-full border bg-white px-2 py-0.5 text-xs'
      }`}
      style={{ borderColor: style.accent, color: style.text }}
    >
      <Icon aria-hidden="true" size={compact ? 12 : 14} className="flex-shrink-0" />
      <span className="min-w-0 break-words">{bookingStatusLabel(status)}</span>
    </p>
  )
}

interface PillBodyProps {
  event: UnifiedCalendarEvent
  style: CardStyle
}

/**
 * Vista mes: una sola columna. A 1280x900 la tarjeta mide unos 90 px y la
 * columna fija de hora de 5rem dejaba 0 px al cliente, que se partia letra
 * por letra (review de #386, 2026-12-22).
 */
const CompactBody: React.FC<PillBodyProps> = ({ event, style }) => (
  <div className="min-w-0 space-y-1">
    <p
      data-testid="agenda-event-time"
      className="flex flex-wrap items-baseline gap-x-1 text-sm font-black leading-tight tabular-nums"
      style={{ color: style.text }}
    >
      <span className="whitespace-nowrap">{formatArgentinaTime(toInstantIso(event.startsAt))}</span>
      <span aria-hidden="true">–</span>
      <span className="whitespace-nowrap">{formatArgentinaTime(toInstantIso(event.endsAt))}</span>
    </p>
    {event.type !== 'block' && <StatusBadge status={event.status} style={style} compact />}
    <p
      className="line-clamp-2 break-words text-sm font-black leading-tight"
      style={{ color: colors2000s.text.primary }}
    >
      {event.title}
    </p>
    <p
      className="line-clamp-2 break-words text-xs font-bold leading-tight"
      style={{ color: colors2000s.text.primary }}
    >
      {event.subtitle}
    </p>
    <p
      className="line-clamp-1 break-words text-xs font-semibold leading-tight"
      style={{ color: colors2000s.text.secondary }}
    >
      {event.staffName}
    </p>
    {event.type !== 'block' && event.addonsLabel && (
      <p
        className="line-clamp-2 break-words text-xs font-bold leading-tight"
        style={{ color: colors2000s.text.secondary }}
      >
        + {event.addonsLabel}
      </p>
    )}
  </div>
)

/** Lista y semana: columna de hora a la izquierda y el turno a la derecha. */
const FullBody: React.FC<PillBodyProps> = ({ event, style }) => (
  <>
    {event.type !== 'block' && (
      <div className="mb-2">
        <StatusBadge status={event.status} style={style} compact={false} />
      </div>
    )}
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
        <p
          className="min-w-0 break-words text-xl font-black leading-tight"
          style={{ color: colors2000s.text.primary }}
        >
          {event.title}
        </p>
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
  </>
)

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

  return (
    <article
      className={`relative min-w-0 rounded-[8px] border ${compact ? 'p-2' : 'p-4'}`}
      style={{
        background: style.background,
        borderColor: style.accent,
        boxShadow: '0 3px 6px rgba(0,0,0,0.05)'
      }}
    >
      {compact ? (
        <CompactBody event={event} style={style} />
      ) : (
        <FullBody event={event} style={style} />
      )}
      {(onViewDetails || (showActions && actions)) && (
        <div
          data-testid="agenda-event-actions"
          className={`flex min-w-0 flex-wrap items-center gap-2 ${compact ? 'mt-2' : 'mt-3'}`}
        >
          {onViewDetails && event.type !== 'block' && (
            <button
              type="button"
              onClick={() => onViewDetails(event)}
              className={`min-h-12 py-2 font-black focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)] ${compact ? 'px-2 text-xs' : 'px-4 text-sm'}`}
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
