import React from 'react'

import {
  Ban,
  Banknote,
  Check,
  CheckCheck,
  ChevronRight,
  CircleHelp,
  Clock3,
  UserRoundX,
  X
} from 'lucide-react'

import { formatArgentinaTime } from '@shared/utils/argentinaTime'

import { buttonStyles2000s, colors2000s, orangeCtaGradient } from '../../../../theme/colors'
import { statusStyle } from '../../../lib/appointmentStatusStyle'
import { bookingStatusLabel } from '../../../lib/bookingStatusLabel'
import { toInstantIso, type UnifiedCalendarEvent } from '../../../lib/calendarEvents'

interface AgendaEventPillProps {
  event: UnifiedCalendarEvent
  compact?: boolean
  isNext?: boolean
  /** Acciones y WhatsApp del turno, ya armados por el contenedor. */
  actions: React.ReactNode
  onViewDetails?: (event: UnifiedCalendarEvent) => void
  interactiveRow?: boolean
  /** Integrated detail affordance used only in the phone's daily agenda. */
  mobileDailyRow?: boolean
  showActions?: boolean
}

type CardStyle = ReturnType<typeof statusStyle>

/**
 * Un icono propio por estado. "Pendiente" y "Pendiente de pago" compartian el
 * reloj y fondos casi iguales (review de #386, 2026-12-22): el icono y el
 * rotulo visible de `StatusBadge` dicen el estado sin depender del color ni
 * del hover. Mobile keeps the explicit label without the redundant icon.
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
      style={{
        borderColor: style.accent,
        color: style.text,
        backgroundColor: compact ? 'transparent' : style.background
      }}
    >
      <Icon aria-hidden="true" size={compact ? 12 : 14} className="hidden flex-shrink-0 md:block" />
      <span className={`min-w-0 ${compact ? 'break-words' : 'whitespace-nowrap'}`}>
        {bookingStatusLabel(status)}
      </span>
    </p>
  )
}

const PAYMENT_STATUS_LABELS: Record<string, string> = {
  pending: 'Cobro pendiente',
  rejected: 'Cobro rechazado',
  approved: 'Cobro acreditado',
  manual_confirmed: 'Cobro registrado',
  refunded: 'Cobro reembolsado',
  expired: 'Cobro vencido'
}

const paymentStatusLabel = (status: string | null | undefined): string | null =>
  status ? (PAYMENT_STATUS_LABELS[status] ?? `Estado de cobro: ${status}`) : null

const paymentStatusIcon = (status: string) => {
  if (status === 'approved' || status === 'manual_confirmed') return Check
  if (status === 'rejected') return X
  if (status === 'refunded' || status === 'expired') return Ban
  if (status === 'pending') return Banknote
  return CircleHelp
}

const ChargeStatusBadge: React.FC<{ status: string | null | undefined; compact: boolean }> = ({
  status,
  compact
}) => {
  const label = paymentStatusLabel(status)
  if (!label || !status) return null
  const Icon = paymentStatusIcon(status)
  return (
    <p
      data-testid="agenda-event-charge-status"
      className={`inline-flex max-w-full items-center gap-1 font-black leading-tight ${
        compact ? 'text-[11px]' : 'rounded-full border bg-white px-2 py-0.5 text-xs'
      }`}
      style={{
        borderColor: colors2000s.border.default,
        color: colors2000s.text.primary,
        backgroundColor: colors2000s.surface.white
      }}
    >
      <Icon aria-hidden="true" size={compact ? 12 : 14} className="flex-shrink-0" />
      {label}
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
      className="break-words text-sm font-bold leading-tight tabular-nums text-[color:var(--agenda-time-text)] md:font-black md:text-[color:var(--agenda-status-text)]"
    >
      {formatArgentinaTime(toInstantIso(event.startsAt))} –{' '}
      {formatArgentinaTime(toInstantIso(event.endsAt))}
    </p>
    {event.type !== 'block' && (
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <StatusBadge status={event.status} style={style} compact />
        {event.type === 'appointment' && (
          <ChargeStatusBadge status={event.charge?.paymentStatus} compact />
        )}
      </div>
    )}
    <p
      className="md:line-clamp-2 break-words text-sm font-black leading-tight"
      style={{ color: colors2000s.text.primary }}
    >
      {event.title}
    </p>
    <p
      className="md:line-clamp-2 break-words text-xs font-bold leading-tight"
      style={{ color: colors2000s.text.primary }}
    >
      {event.subtitle}
    </p>
    <p
      className="md:line-clamp-1 break-words text-xs font-semibold leading-tight"
      style={{ color: colors2000s.text.secondary }}
    >
      {event.staffName}
    </p>
    {event.type !== 'block' && event.addonsLabel && (
      <p
        className="md:line-clamp-2 break-words text-xs font-bold leading-tight"
        style={{ color: colors2000s.text.secondary }}
      >
        + {event.addonsLabel}
      </p>
    )}
  </div>
)

/** Lista y semana: columna horaria extendida junto a datos y acciones del turno. */
const FullBody: React.FC<
  PillBodyProps & { isNext: boolean; actionRow: React.ReactNode; dailyInteractive?: boolean }
> = ({ event, style, isNext, actionRow, dailyInteractive = false }) => {
  const statusRow =
    event.type === 'block' ? null : (
      <div
        data-testid="agenda-event-status-row"
        className={dailyInteractive ? 'mt-1 sm:mt-2' : 'col-span-2 min-w-0 mt-2'}
      >
        <div
          className={`flex min-w-0 flex-wrap items-center gap-x-2 ${dailyInteractive ? 'gap-y-0.5 sm:gap-y-1' : 'gap-y-1'}`}
        >
          <StatusBadge status={event.status} style={style} compact={false} />
          {event.type === 'appointment' && (
            <ChargeStatusBadge status={event.charge?.paymentStatus} compact={false} />
          )}
        </div>
      </div>
    )

  return (
    <div className="grid min-w-0 grid-cols-[3.5rem_minmax(0,1fr)] gap-x-2 gap-y-1 sm:grid-cols-[5rem_minmax(0,1fr)] sm:gap-x-3 sm:gap-y-2">
      <div
        data-testid="agenda-event-time-column"
        className={`${dailyInteractive && actionRow ? 'row-span-2' : ''} flex min-w-0 flex-col items-center border-r pr-2 ${
          isNext ? 'justify-start pt-1' : 'justify-center'
        }`}
        style={{ borderColor: colors2000s.border.light }}
      >
        <p
          data-testid="agenda-event-time"
          className="flex flex-col items-center gap-1 text-sm font-bold leading-tight tabular-nums text-[color:var(--agenda-time-text)] sm:text-base md:font-black md:text-[color:var(--agenda-status-text)]"
        >
          {formatArgentinaTime(toInstantIso(event.startsAt))}
          <br />
          {formatArgentinaTime(toInstantIso(event.endsAt))}
        </p>
        {isNext && (
          <strong
            className="mt-1 rounded-[4px] px-1.5 py-0.5 text-[11px] font-black leading-tight"
            style={{
              background: colors2000s.status.warning.bg,
              color: colors2000s.status.warning.text
            }}
          >
            Próximo
          </strong>
        )}
      </div>
      <div className="min-w-0">
        <p
          className={`min-w-0 break-words leading-tight ${dailyInteractive ? 'text-base font-bold sm:text-xl sm:font-black' : 'text-lg font-black sm:text-xl'}`}
          style={{ color: colors2000s.text.primary }}
        >
          {event.title}
        </p>
        <p
          className={`mt-1 break-words leading-tight ${dailyInteractive ? 'text-[13px] font-medium sm:text-base sm:font-bold' : 'text-sm font-bold sm:text-base'}`}
          style={{ color: colors2000s.text.primary }}
        >
          {event.subtitle} · {event.staffName}
        </p>
        {event.type !== 'block' && event.addonsLabel && (
          <p
            className="mt-1 break-words text-sm font-bold leading-tight"
            style={{ color: colors2000s.text.secondary }}
          >
            + {event.addonsLabel}
          </p>
        )}
        {dailyInteractive && statusRow}
      </div>
      {!dailyInteractive && statusRow}
      {actionRow && (
        <div className={`${dailyInteractive ? 'col-start-2' : 'col-span-2'} min-w-0`}>
          {actionRow}
        </div>
      )}
    </div>
  )
}

/**
 * Pastilla de un evento en las vistas semana, mes y lista (F11c-08). Solo
 * pinta; que acciones ofrece lo decide `CalendarContainer`.
 */
export const AgendaEventPill: React.FC<AgendaEventPillProps> = ({
  event,
  compact = false,
  isNext = false,
  actions,
  onViewDetails,
  interactiveRow = false,
  mobileDailyRow = false,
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

  const isInteractiveRow = interactiveRow && event.type !== 'block' && Boolean(onViewDetails)
  const hasMobileDailyDetailStrip = mobileDailyRow && isInteractiveRow
  const canRenderActions =
    event.type !== 'block' &&
    ((onViewDetails !== undefined && !isInteractiveRow) ||
      (showActions && actions !== null && actions !== undefined))
  const actionRow = canRenderActions ? (
    <div
      data-testid="agenda-event-actions"
      className={`flex min-w-0 flex-wrap items-center gap-2 ${compact ? 'mt-2' : ''} ${isInteractiveRow ? '' : 'whitespace-nowrap'}`}
    >
      {onViewDetails && !isInteractiveRow && (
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
  ) : null

  return (
    <article
      className={`relative min-w-0 rounded-[8px] border bg-white md:bg-[var(--agenda-status-background)] border-[var(--agenda-neutral-border)] md:border-[var(--agenda-status-border)] ${hasMobileDailyDetailStrip ? 'overflow-hidden p-0' : isInteractiveRow ? 'p-1 sm:p-4' : compact ? 'p-2' : 'p-4'}`}
      style={
        {
          '--agenda-status-background': style.background,
          '--agenda-status-border': style.accent,
          '--agenda-status-text': style.text,
          '--agenda-neutral-border': colors2000s.border.light,
          '--agenda-time-text': colors2000s.text.primary
        } as React.CSSProperties
      }
    >
      {compact ? (
        <>
          <CompactBody event={event} style={style} />
          {actionRow}
        </>
      ) : isInteractiveRow ? (
        <>
          <div
            role="button"
            tabIndex={0}
            data-testid="agenda-event-row-action"
            onClick={() => onViewDetails?.(event)}
            onKeyDown={(keyboardEvent) => {
              if (
                (keyboardEvent.key === 'Enter' || keyboardEvent.key === ' ') &&
                !keyboardEvent.repeat
              ) {
                keyboardEvent.preventDefault()
                keyboardEvent.currentTarget.click()
              }
            }}
            className={`flex min-h-20 w-full min-w-0 items-stretch text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-[var(--color-brand-accent)] sm:min-h-12 ${hasMobileDailyDetailStrip ? 'gap-0 rounded-[8px]' : 'items-center gap-1 rounded-[4px] px-1 py-2 sm:px-0 sm:py-0'}`}
          >
            <span className="sr-only">Ver turno</span>
            <div
              className={`min-w-0 flex-1 ${hasMobileDailyDetailStrip ? 'flex items-center px-2 py-2' : ''}`}
            >
              <FullBody
                event={event}
                style={style}
                isNext={isNext}
                actionRow={null}
                dailyInteractive
              />
            </div>
            {hasMobileDailyDetailStrip ? (
              <span
                data-testid="agenda-event-detail-strip"
                aria-hidden="true"
                className="flex w-9 flex-shrink-0 items-center justify-center self-stretch rounded-r-[8px]"
                style={{ background: orangeCtaGradient }}
              >
                <ChevronRight size={18} className="text-white" />
              </span>
            ) : (
              <ChevronRight
                aria-hidden="true"
                size={18}
                className="flex-shrink-0"
                style={{ color: colors2000s.text.secondary }}
              />
            )}
          </div>
          {actionRow && (
            <div className="hidden min-w-0 px-1 pb-1 sm:block sm:px-0 sm:pb-0">{actionRow}</div>
          )}
        </>
      ) : (
        <FullBody event={event} style={style} isNext={isNext} actionRow={actionRow} />
      )}
    </article>
  )
}
