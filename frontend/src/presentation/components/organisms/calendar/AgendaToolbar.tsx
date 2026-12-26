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
  /** En teléfono la vista lista es fija; la preferencia de escritorio se conserva. */
  mobileList?: boolean
  /** El listado móvil puede acotarse al día seleccionado si el rango se recorta. */
  mobileSingleDay?: boolean
  onToggleMobileRange?: () => void
  /** Tienda suspendida: POST /appointments/ responde 402 (FF-15). */
  readOnlyReason?: string | null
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
    className="flex flex-col 2xl:flex-row items-stretch 2xl:items-center justify-between gap-4 2xl:gap-6 p-4 sm:p-6 rounded-[8px]"
    style={panelStyle}
  >
    <div className="flex items-center gap-4">
      <div
        className="w-12 h-12 rounded-[6px] text-white flex items-center justify-center flex-shrink-0"
        style={{
          background: orangeCtaGradient,
          boxShadow: `${colors2000s.shadows.insetLight}, ${colors2000s.shadows.outer}`
        }}
      >
        <CalendarIcon size={24} />
      </div>
      <div>
        <h2
          tabIndex={-1}
          data-agenda-detail-focus-toolbar=""
          className="text-2xl font-black uppercase tracking-tight leading-none mb-1 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
          style={{ color: colors2000s.text.primary }}
        >
          Agenda
        </h2>
        <p
          className="text-[10px] font-black uppercase tracking-widest"
          style={{ color: colors2000s.text.secondary }}
        >
          {mobileList
            ? 'Agenda diaria, día, semana, mes y lista'
            : 'Vistas agenda diaria, día, semana, mes y lista'}
        </p>
      </div>
    </div>

    <div className="flex w-full min-w-0 items-center justify-center gap-2 2xl:w-auto 2xl:gap-4">
      <button
        type="button"
        onClick={onPrev}
        aria-label="Anterior"
        className="min-h-12 min-w-12 flex items-center justify-center transition-all active:scale-90 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
        style={buttonStyles2000s.default}
      >
        <ChevronLeft size={20} className="text-gray-600" />
      </button>
      <div className="min-w-0 flex-1 px-1 text-center sm:flex-initial sm:min-w-[200px] sm:px-6">
        <p
          className="text-[9px] font-black uppercase tracking-widest mb-0.5"
          style={{ color: colors2000s.orange.accent }}
        >
          {VIEW_LABELS[view]}
        </p>
        <p
          className="text-sm font-black uppercase tracking-tight sm:text-base"
          style={{ color: colors2000s.text.primary }}
        >
          {formatAgendaDateLabel(format(selectedDate, 'yyyy-MM-dd'))}
        </p>
      </div>
      <button
        type="button"
        onClick={onNext}
        aria-label="Siguiente"
        className="min-h-12 min-w-12 flex items-center justify-center transition-all active:scale-90 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
        style={buttonStyles2000s.default}
      >
        <ChevronRight size={20} className="text-gray-600" />
      </button>
    </div>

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
        className="flex min-h-12 items-center gap-2 rounded-md px-3 text-sm font-bold"
        style={fieldStyle}
      >
        Otra fecha
        <input
          aria-label="Otra fecha"
          type="date"
          value={format(selectedDate, 'yyyy-MM-dd')}
          onChange={(event) => onDateChange(event.target.value)}
          className="min-h-12 min-w-0 rounded px-2 text-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
          style={{ color: colors2000s.text.primary, background: 'white' }}
        />
      </label>
    </div>

    <div className="flex w-full min-w-0 flex-wrap items-center justify-between gap-2 2xl:w-auto 2xl:justify-end">
      {mobileList ? (
        <div className="flex w-full flex-col gap-2">
          <div className="grid grid-cols-2 gap-2">
            <button
              type="button"
              onClick={() => onViewChange('daily')}
              aria-pressed={view === 'daily'}
              className="min-h-12 px-3 py-2 text-sm font-bold focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
              style={view === 'daily' ? buttonStyles2000s.selected : buttonStyles2000s.default}
            >
              Agenda del día
            </button>
            <button
              type="button"
              onClick={() => onViewChange('list')}
              aria-pressed={view === 'list'}
              className="min-h-12 px-3 py-2 text-sm font-bold focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
              style={view === 'list' ? buttonStyles2000s.selected : buttonStyles2000s.default}
            >
              Lista
            </button>
          </div>
          <select
            aria-label="Vista de agenda"
            value={view}
            onChange={(event) => onViewChange(event.target.value as CalendarView)}
            className="min-h-12 w-full px-3 text-sm font-bold focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
            style={buttonStyles2000s.default}
          >
            {(Object.keys(VIEW_LABELS) as CalendarView[]).map((viewKey) => (
              <option key={viewKey} value={viewKey}>
                {VIEW_LABELS[viewKey]}
              </option>
            ))}
          </select>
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
                  style={buttonStyles2000s.default}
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
      <button
        type="button"
        onClick={onNewAppointment}
        disabled={readOnlyReason !== null}
        title={readOnlyReason ?? undefined}
        className="min-h-12 px-6 py-4 rounded-xl flex items-center gap-2 font-black uppercase tracking-widest text-xs disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
        style={buttonStyles2000s.selected}
      >
        <Plus size={18} /> Nuevo turno
      </button>
    </div>
  </div>
)
