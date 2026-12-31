import React from 'react'

import { addDays, format } from 'date-fns'
import { Calendar as CalendarIcon, ChevronLeft, ChevronRight, Plus } from 'lucide-react'

import { buttonStyles2000s, colors2000s, orangeCtaGradient } from '../../../../theme/colors'
import { dateFromAgendaKey, formatAgendaDateLabel } from '../../../lib/agendaDate'
import { fieldStyle, panelStyle } from '../../../lib/calendarStyles'

export type CalendarView = 'daily' | 'day' | 'week' | 'month' | 'list'

const nextAgendaKey = (key: string): string | null => {
  const date = dateFromAgendaKey(key)
  return date ? format(addDays(date, 1), 'yyyy-MM-dd') : null
}

const compactAgendaDateLabel = (dateKey: string): string => {
  const date = dateFromAgendaKey(dateKey)
  if (!date) return dateKey
  const weekday = formatAgendaDateLabel(dateKey).split(' ')[0] ?? ''
  return `${weekday.charAt(0).toUpperCase()}${weekday.slice(1, 3)}. ${format(date, 'dd/MM/yy')}`
}

const VIEW_LABELS: Record<CalendarView, string> = {
  daily: 'Agenda del día',
  day: 'Día',
  week: 'Semana',
  month: 'Mes',
  list: 'Lista'
}

interface AgendaToolbarProps {
  view: CalendarView
  selectedDate: Date
  todayKey?: string
  onPrev: () => void
  onNext: () => void
  onToday?: () => void
  onTomorrow?: () => void
  onDateChange?: (dateKey: string) => void
  onViewChange: (view: CalendarView) => void
  onNewAppointment: () => void
  /** En teléfono usa controles compactos; la preferencia de escritorio se conserva. */
  mobileList?: boolean
  /** El listado móvil puede acotarse al día seleccionado si el rango se recorta. */
  mobileSingleDay?: boolean
  onToggleMobileRange?: () => void
  /** Tienda suspendida: POST /appointments/ responde 402 (FF-15). */
  readOnlyReason?: string | null
}

interface MobileDateControlProps {
  selectedDate: Date
  onDateChange: (dateKey: string) => void
}

const MobileDateControl: React.FC<MobileDateControlProps> = ({ selectedDate, onDateChange }) => {
  const inputRef = React.useRef<HTMLInputElement>(null)
  const [showNativeInput, setShowNativeInput] = React.useState(false)

  const openDatePicker = () => {
    const input = inputRef.current
    if (!input) return

    const nativeDateInput = input as HTMLInputElement & { showPicker?: () => void }
    if (typeof nativeDateInput.showPicker === 'function') {
      try {
        nativeDateInput.showPicker()
        return
      } catch {
        // Si el navegador rechaza el picker, se muestra y enfoca el input nativo.
      }
    }

    setShowNativeInput(true)
    input.focus()
  }

  return (
    <div
      data-testid="agenda-mobile-date-control"
      className="relative flex min-h-12 min-w-0 flex-1 items-center justify-center rounded-md px-1 text-sm font-bold tracking-tight focus-within:outline focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-[var(--color-brand-accent)] sm:text-sm"
      style={{
        ...fieldStyle,
        border: `1px solid ${colors2000s.border.light}`,
        boxShadow: 'none'
      }}
    >
      {!showNativeInput && (
        <button
          type="button"
          aria-label={`Elegir fecha: ${formatAgendaDateLabel(format(selectedDate, 'yyyy-MM-dd'))}`}
          onClick={openDatePicker}
          className="flex min-h-12 w-full items-center justify-center whitespace-nowrap focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
        >
          {compactAgendaDateLabel(format(selectedDate, 'yyyy-MM-dd'))}
        </button>
      )}
      <input
        ref={inputRef}
        aria-label={`Otra fecha: ${formatAgendaDateLabel(format(selectedDate, 'yyyy-MM-dd'))}`}
        type="date"
        value={format(selectedDate, 'yyyy-MM-dd')}
        onChange={(event) => {
          onDateChange(event.target.value)
          setShowNativeInput(false)
        }}
        tabIndex={showNativeInput ? 0 : -1}
        className={
          showNativeInput
            ? 'min-h-12 min-w-0 w-full rounded px-1 text-xs focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]'
            : 'sr-only'
        }
        style={
          showNativeInput ? { color: colors2000s.text.primary, background: 'white' } : undefined
        }
      />
    </div>
  )
}

/**
 * Cabecera de la agenda (F11c-08): titulo, navegacion de fechas, vistas y
 * turno nuevo. Solo pinta; el salto de cada flecha lo decide el contenedor.
 */
export const AgendaToolbar: React.FC<AgendaToolbarProps> = ({
  view,
  selectedDate,
  todayKey = format(selectedDate, 'yyyy-MM-dd'),
  onPrev,
  onNext,
  onToday = () => undefined,
  onTomorrow = () => undefined,
  onDateChange = () => undefined,
  onViewChange,
  onNewAppointment,
  mobileList = false,
  mobileSingleDay = false,
  onToggleMobileRange,
  readOnlyReason = null
}) => (
  <div
    className={
      mobileList
        ? 'flex min-w-0 flex-col items-stretch justify-between gap-0.5'
        : 'flex min-w-0 flex-col items-stretch justify-between rounded-[8px] gap-4 p-4 sm:p-6 2xl:flex-row 2xl:flex-wrap 2xl:items-center 2xl:gap-6'
    }
    style={mobileList ? undefined : panelStyle}
  >
    <div
      data-testid="agenda-header-row"
      className={
        mobileList
          ? 'flex min-w-0 items-center justify-between gap-2'
          : 'flex min-w-0 items-center justify-between gap-4'
      }
    >
      <div className="flex min-w-0 items-center gap-2 sm:gap-3">
        {!mobileList && (
          <div
            className="h-10 w-10 rounded-[6px] text-white flex items-center justify-center flex-shrink-0 sm:h-12 sm:w-12"
            style={{
              background: orangeCtaGradient,
              boxShadow: `${colors2000s.shadows.insetLight}, ${colors2000s.shadows.outer}`
            }}
          >
            <CalendarIcon size={24} />
          </div>
        )}
        <h2
          tabIndex={-1}
          data-agenda-detail-focus-toolbar=""
          className={`text-xl tracking-tight leading-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)] sm:text-2xl ${mobileList ? 'font-bold' : 'font-black uppercase'}`}
          style={{ color: colors2000s.text.primary }}
        >
          Agenda
        </h2>
      </div>
      <button
        type="button"
        onClick={onNewAppointment}
        disabled={readOnlyReason !== null}
        title={readOnlyReason ?? undefined}
        className={`min-h-12 shrink-0 rounded-xl px-2 py-2 flex items-center gap-1 font-black tracking-normal disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)] ${mobileList ? 'text-sm' : 'text-[10px] uppercase sm:gap-2 sm:px-6 sm:py-4 sm:text-xs sm:tracking-widest'}`}
        style={{ ...buttonStyles2000s.selected, ...(mobileList ? { minHeight: 48 } : {}) }}
      >
        <Plus size={18} /> Nuevo turno
      </button>
    </div>

    <div
      role="group"
      aria-label="Navegación de fecha"
      className={
        mobileList
          ? 'flex w-full min-w-0 items-center justify-center gap-1'
          : 'flex w-full min-w-0 items-center justify-center gap-2 2xl:w-auto 2xl:gap-4'
      }
    >
      <button
        type="button"
        onClick={onPrev}
        aria-label="Anterior"
        className="min-h-12 min-w-12 flex items-center justify-center transition-all active:scale-90 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
        style={{
          ...buttonStyles2000s.default,
          ...(mobileList ? { minHeight: 48, minWidth: 48 } : {})
        }}
      >
        <ChevronLeft size={20} className="text-gray-600" />
      </button>
      {mobileList ? (
        <MobileDateControl selectedDate={selectedDate} onDateChange={onDateChange} />
      ) : (
        <div className="min-w-0 flex-1 px-1 text-center sm:flex-initial sm:min-w-[200px] sm:px-6">
          <p
            className="text-sm font-black uppercase tracking-tight sm:text-base"
            style={{ color: colors2000s.text.primary }}
          >
            {formatAgendaDateLabel(format(selectedDate, 'yyyy-MM-dd'))}
          </p>
        </div>
      )}
      {mobileList && (
        <button
          type="button"
          onClick={onToday}
          aria-pressed={format(selectedDate, 'yyyy-MM-dd') === todayKey}
          className="min-h-12 min-w-12 px-2 text-xs font-bold focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
          style={{
            ...buttonStyles2000s.default,
            ...(mobileList ? { minHeight: 48, minWidth: 48 } : {})
          }}
        >
          Hoy
        </button>
      )}
      <button
        type="button"
        onClick={onNext}
        aria-label="Siguiente"
        className="min-h-12 min-w-12 flex items-center justify-center transition-all active:scale-90 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
        style={{
          ...buttonStyles2000s.default,
          ...(mobileList ? { minHeight: 48, minWidth: 48 } : {})
        }}
      >
        <ChevronRight size={20} className="text-gray-600" />
      </button>
    </div>

    {!mobileList && (
      <div
        role="group"
        aria-label="Elegir fecha"
        className="flex w-full flex-wrap items-center justify-center gap-2 2xl:w-auto"
      >
        <button
          type="button"
          onClick={onToday}
          aria-pressed={format(selectedDate, 'yyyy-MM-dd') === todayKey}
          className="min-h-12 min-w-12 px-4 py-2 text-sm font-bold focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
          style={
            format(selectedDate, 'yyyy-MM-dd') === todayKey
              ? buttonStyles2000s.selected
              : buttonStyles2000s.default
          }
        >
          Hoy
        </button>
        <button
          type="button"
          onClick={onTomorrow}
          aria-pressed={format(selectedDate, 'yyyy-MM-dd') === nextAgendaKey(todayKey)}
          className="min-h-12 min-w-12 px-4 py-2 text-sm font-bold focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
          style={
            format(selectedDate, 'yyyy-MM-dd') === nextAgendaKey(todayKey)
              ? buttonStyles2000s.selected
              : buttonStyles2000s.default
          }
        >
          Mañana
        </button>
        <label
          className="flex min-h-12 min-w-0 items-center gap-2 rounded-md px-3 text-sm font-bold"
          style={fieldStyle}
        >
          <span className="whitespace-nowrap">Otra fecha</span>
          <input
            aria-label="Otra fecha"
            type="date"
            value={format(selectedDate, 'yyyy-MM-dd')}
            onChange={(event) => onDateChange(event.target.value)}
            className="min-h-12 min-w-0 w-full rounded px-2 text-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
            style={{ color: colors2000s.text.primary, background: 'white' }}
          />
        </label>
      </div>
    )}

    <div className="flex w-full min-w-0 flex-wrap items-center justify-between gap-2 2xl:w-auto 2xl:justify-end">
      {mobileList ? (
        <div className="flex w-full flex-col gap-2">
          <div role="group" aria-label="Vista de agenda" className="grid min-w-0 grid-cols-4 gap-1">
            {(['daily', 'week', 'month'] as const).map((viewKey) => (
              <button
                key={viewKey}
                type="button"
                onClick={() => onViewChange(viewKey)}
                aria-pressed={view === viewKey}
                className="min-h-12 px-2 py-2 text-sm font-bold focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
                style={{
                  ...(view === viewKey ? buttonStyles2000s.selected : buttonStyles2000s.default),
                  minHeight: 48
                }}
              >
                {viewKey === 'daily' ? 'Día' : VIEW_LABELS[viewKey]}
              </button>
            ))}
            <select
              aria-label="Otras vistas"
              value={view === 'day' || view === 'list' ? view : ''}
              onChange={(event) => onViewChange(event.target.value as CalendarView)}
              className="min-h-12 w-full min-w-0 px-1 text-sm font-bold focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
              style={{
                ...(view === 'day' || view === 'list'
                  ? buttonStyles2000s.selected
                  : buttonStyles2000s.default),
                minHeight: 48
              }}
            >
              <option value="" disabled>
                Más
              </option>
              <option value="day">Grilla horaria</option>
              <option value="list">Lista</option>
            </select>
          </div>
          {view === 'list' && (
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span
                role="status"
                className="px-3 py-2 rounded-md text-xs font-bold"
                style={{ color: colors2000s.text.secondary, background: 'white' }}
              >
                Lista en móvil · {mobileSingleDay ? '1 día' : '14 días'}
              </span>
              {onToggleMobileRange && (
                <button
                  type="button"
                  onClick={onToggleMobileRange}
                  className="min-h-12 px-3 py-2 rounded-md text-xs font-bold focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
                  style={{
                    ...buttonStyles2000s.default,
                    ...(mobileList ? { minHeight: 48, minWidth: 48 } : {})
                  }}
                >
                  {mobileSingleDay ? 'Ver 14 días' : 'Ver solo este día'}
                </button>
              )}
            </div>
          )}
        </div>
      ) : (
        <div
          role="group"
          aria-label="Vista de agenda"
          className="flex flex-wrap items-center gap-2 sm:gap-3 p-2 rounded-[6px] border"
          style={fieldStyle}
        >
          {(Object.keys(VIEW_LABELS) as CalendarView[]).map((viewKey) => (
            <button
              key={viewKey}
              type="button"
              onClick={() => onViewChange(viewKey)}
              aria-pressed={view === viewKey}
              className="min-h-12 px-4 py-2 rounded-xl text-[10px] font-black uppercase tracking-widest focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
              style={view === viewKey ? buttonStyles2000s.selected : buttonStyles2000s.default}
            >
              {VIEW_LABELS[viewKey]}
            </button>
          ))}
        </div>
      )}
    </div>
  </div>
)
