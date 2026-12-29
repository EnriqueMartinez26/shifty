import React, { useEffect, useMemo, useRef, useState } from 'react'

import {
  addDays,
  addMonths,
  endOfMonth,
  endOfWeek,
  format,
  setDate,
  startOfDay,
  startOfMonth,
  startOfWeek,
  subDays
} from 'date-fns'

import { getErrorMessage, isStateConflictError } from '@shared/errors/getErrorMessage'
import { formatArgentinaDate, formatArgentinaTime } from '@shared/utils/argentinaTime'
import { buildCancellationMessage, buildRebookUrl } from '@shared/utils/clientWhatsApp'
import { buildWaMeUrl } from '@shared/utils/whatsAppPhone'

import { BlocksPanel, type EditableBlock } from './BlocksPanel'
import {
  RescheduleAppointmentDialog,
  type ReschedulableAppointment
} from './RescheduleAppointmentDialog'
import { colors2000s } from '../../theme/colors'
import {
  AppointmentActions,
  type AppointmentAction
} from '../components/molecules/AppointmentActions'
import { ClientWhatsAppButton } from '../components/molecules/ClientWhatsAppButton'
import { NoEmailCancelNudge } from '../components/molecules/NoEmailCancelNudge'
import { QueryErrorNotice } from '../components/molecules/QueryErrorNotice'
import { AbsencesTimeline } from '../components/organisms/calendar/AbsencesTimeline'
import { AgendaAppointmentDetail } from '../components/organisms/calendar/AgendaAppointmentDetail'
import { AgendaDailyList } from '../components/organisms/calendar/AgendaDailyList'
import { AgendaDayView } from '../components/organisms/calendar/AgendaDayView'
import { AgendaEventPill } from '../components/organisms/calendar/AgendaEventPill'
import { AgendaListView } from '../components/organisms/calendar/AgendaListView'
import { AgendaRangeGrid } from '../components/organisms/calendar/AgendaRangeGrid'
import { AgendaToolbar, type CalendarView } from '../components/organisms/calendar/AgendaToolbar'
import { NewAppointmentModal } from '../components/organisms/NewAppointmentModal'
import { useAuth } from '../context/AuthContext'
import {
  ROLE_PROFESSIONAL,
  ROLE_RECEPTIONIST,
  ROLE_STORE_ADMIN,
  ROLE_SUPER_ADMIN,
  canonicalRole,
  hasAnyRole
} from '../context/roles'
import { useAppointmentBlocks, useDeleteAppointmentBlock } from '../hooks/useAppointmentBlocks'
import {
  useCalendarAgenda,
  useCancelAppointment,
  useCompleteAppointment,
  useConfirmAppointment,
  useMarkAbsentAppointment,
  useReleaseAppointment
} from '../hooks/useCalendarAgenda'
import { useConfirm } from '../hooks/useConfirm'
import { useManagedStaff } from '../hooks/useManagedStaff'
import { useStoreSettings } from '../hooks/useStores'
import { useStoreWriteAccess } from '../hooks/useStoreWriteAccess'
import { currentArgentinaDateKey, dateFromAgendaKey } from '../lib/agendaDate'
import { initialAgendaView, saveAgendaView } from '../lib/agendaViewPreference'
import {
  NO_EVENTS,
  buildUnifiedEvents,
  groupEventsByDay,
  toInstantIso,
  type UnifiedCalendarEvent
} from '../lib/calendarEvents'
import {
  MIN_APPOINTMENT_MINUTES,
  buildDayGrid,
  gridPlacement,
  rangeFromInstants
} from '../lib/calendarGrid'
import { mondayBasedWeekday, storeRangesFor, workingRangesFor } from '../lib/staffHours'

const MOBILE_CALENDAR_QUERY = '(max-width: 767px)'

const isPhoneViewport = (): boolean =>
  typeof window !== 'undefined' &&
  typeof window.matchMedia === 'function' &&
  window.matchMedia(MOBILE_CALENDAR_QUERY).matches

const truncatedAgendaMessage = (
  shown: number,
  total: number,
  view: CalendarView,
  isPhone: boolean,
  mobileSingleDay: boolean
): string => {
  if (!isPhone) {
    return `Se muestran ${shown} de ${total} turnos de este rango. Pasá a día o semana para reducir el rango y consultar los demás.`
  }
  if (view === 'list') {
    return mobileSingleDay
      ? `Se muestran ${shown} de ${total} turnos de este día. El día también supera el límite; usá Anterior o Siguiente para revisar otros días.`
      : `Se muestran ${shown} de ${total} turnos de este rango. Usá “Ver solo este día” para reducirlo y consultar el resto.`
  }
  if (view === 'day') {
    return `Se muestran ${shown} de ${total} turnos de este día. El día también supera el límite; usá Anterior o Siguiente para revisar otros días.`
  }
  if (view === 'daily') {
    return `Se muestran ${shown} de ${total} turnos de este día. El día también supera el límite; usá Anterior o Siguiente para revisar otros días.`
  }
  if (view === 'week') {
    return `Se muestran ${shown} de ${total} turnos de esta semana. Usá Anterior o Siguiente para revisar otras semanas.`
  }
  return `Se muestran ${shown} de ${total} turnos de este mes. Usá Anterior o Siguiente para revisar otros meses.`
}

export const CalendarContainer: React.FC = () => {
  // Las acciones del detalle del turno piden confirmacion con el detalle
  // abierto: la confirmacion va por encima (solo en la Agenda, #387).
  const { confirm, confirmDialog } = useConfirm({ stackAboveDialogs: true })
  const { user } = useAuth()
  // Roles canonicos (legacy 'admin'/'staff' incluidos), como el backend (FF-14).
  const canReleaseAppointments = hasAnyRole(
    user?.role,
    [ROLE_STORE_ADMIN, ROLE_SUPER_ADMIN],
    user?.is_global_admin
  )
  // Confirmar, completar y ausente: admin o personal (mismo criterio que la API).
  const canManageAppointments =
    canReleaseAppointments || canonicalRole(user?.role) === ROLE_PROFESSIONAL
  // `/appointments/search` expone los cobros a estos roles, nunca a recepción.
  const canViewAppointmentCharges = canManageAppointments
  // Bloqueos: admin y profesional (este, para cualquier profesional,
  // D-20260929-08); recepcion los ve sin gestionarlos (D-20260929-09).
  // Cancelar turnos en bloque es solo de administradores (FF-34).
  const canManageBlocks = canManageAppointments
  const canCancelAffected = canReleaseAppointments
  // Cancelar o reprogramar (D-20260929-03): administracion y recepcion,
  // cualquier turno; el profesional, solo los de su agenda (su ficha comparte
  // id con su usuario). Es solo lo que se ofrece: la guarda es el backend (403).
  const currentRole = canonicalRole(user?.role, user?.is_global_admin)
  const cancelsAnyAppointment = canReleaseAppointments || currentRole === ROLE_RECEPTIONIST
  const canCancelOrRescheduleOf = (staffId: string) =>
    cancelsAnyAppointment ||
    (currentRole === ROLE_PROFESSIONAL && Boolean(user?.public_id) && staffId === user?.public_id)
  // Tienda suspendida (FF-15): se deshabilita lo que el backend responde con
  // 402; cancelar y liberar siguen (D-20260930-12).
  const writeAccess = useStoreWriteAccess()
  const readOnlyReason = writeAccess.readOnly ? writeAccess.reason : null
  const [todayKey, setTodayKey] = useState(currentArgentinaDateKey)
  const [now, setNow] = useState(() => new Date())
  const [selectedDate, setSelectedDate] = useState(
    () => dateFromAgendaKey(currentArgentinaDateKey()) ?? new Date()
  )
  const hasExplicitDateSelection = useRef(false)
  const [isPhone, setIsPhone] = useState(isPhoneViewport)
  const [mobileSingleDay, setMobileSingleDay] = useState(false)
  // La preferencia persistida sigue siendo la de escritorio; en el teléfono
  // cada instancia arranca en la Agenda del día y permite elegir cualquier vista.
  const [view, setView] = useState<CalendarView>(() => initialAgendaView(user?.public_id))
  const [mobileView, setMobileView] = useState<CalendarView>('daily')
  const activeView: CalendarView = isPhone ? mobileView : view

  useEffect(() => {
    const refreshBusinessClock = () => {
      const currentNow = new Date()
      const nextTodayKey = currentArgentinaDateKey(currentNow)
      setNow(currentNow)
      setTodayKey(nextTodayKey)
      if (!hasExplicitDateSelection.current) {
        const nextToday = dateFromAgendaKey(nextTodayKey)
        if (nextToday) setSelectedDate(nextToday)
      }
    }
    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') refreshBusinessClock()
    }
    const interval = window.setInterval(refreshBusinessClock, 60_000)
    window.addEventListener('focus', refreshBusinessClock)
    document.addEventListener('visibilitychange', onVisibilityChange)
    return () => {
      window.clearInterval(interval)
      window.removeEventListener('focus', refreshBusinessClock)
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
  }, [])

  const todayDate = dateFromAgendaKey(todayKey) ?? selectedDate
  const setExplicitDate = (date: Date) => {
    hasExplicitDateSelection.current = true
    setSelectedDate(date)
  }
  const selectToday = () => {
    hasExplicitDateSelection.current = false
    setSelectedDate(todayDate)
  }
  const selectTomorrow = () => setExplicitDate(addDays(todayDate, 1))
  const selectDateKey = (dateKey: string) => {
    const nextDate = dateFromAgendaKey(dateKey)
    if (nextDate) setExplicitDate(nextDate)
  }

  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return
    const query = window.matchMedia(MOBILE_CALENDAR_QUERY)
    const onChange = () => setIsPhone(query.matches)
    onChange()
    query.addEventListener('change', onChange)
    return () => query.removeEventListener('change', onChange)
  }, [])

  // Al navegar meses, conservá el día original aunque un mes corto lo limite.
  const monthAnchorDay = useRef<number | null>(view === 'month' ? selectedDate.getDate() : null)
  const previousPhoneViewport = useRef(isPhone)

  useEffect(() => {
    if (previousPhoneViewport.current && !isPhone && view === 'month') {
      monthAnchorDay.current = selectedDate.getDate()
    }
    previousPhoneViewport.current = isPhone
  }, [isPhone, selectedDate, view])

  const changeView = (next: CalendarView) => {
    if (next === 'month' && activeView !== 'month') monthAnchorDay.current = selectedDate.getDate()
    else if (next !== 'month') monthAnchorDay.current = null
    if (isPhone) {
      setMobileView(next)
      return
    }
    setView(next)
    saveAgendaView(user?.public_id, next)
  }
  const [message, setMessage] = useState('')
  // Turno recien cancelado de alguien sin email: el aviso para mandarle por
  // WhatsApp (href null si no hay telefono legible o no se ve). Vale para la
  // vista y el dia en que se cancelo: al cambiar de dia o de vista deja de
  // mostrarse (se compara en el render, sin efecto).
  const [noEmailNudge, setNoEmailNudge] = useState<{
    whatsappHref: string | null
    scope: string
  } | null>(null)
  const [isNewAppointmentOpen, setIsNewAppointmentOpen] = useState(false)
  const [detailAppointmentId, setDetailAppointmentId] = useState<string | null>(null)
  // El panel de bloqueos se remonta con `key` al elegir otro bloqueo: sin
  // efecto que copie el bloqueo al formulario (regla 27).
  const [blockToEdit, setBlockToEdit] = useState<EditableBlock | null>(null)
  const [rescheduleTarget, setRescheduleTarget] = useState<ReschedulableAppointment | null>(null)
  const focusAgendaAfterReschedule = useRef(false)

  useEffect(() => {
    if (rescheduleTarget !== null || !focusAgendaAfterReschedule.current) return
    focusAgendaAfterReschedule.current = false
    document.querySelector<HTMLElement>('[data-agenda-detail-focus-toolbar]')?.focus()
  }, [rescheduleTarget])

  const rangeStart = useMemo(() => {
    if (activeView === 'daily' || activeView === 'day' || activeView === 'list') return selectedDate
    if (activeView === 'week') return startOfWeek(selectedDate, { weekStartsOn: 1 })
    return startOfMonth(selectedDate)
  }, [activeView, selectedDate])

  const rangeEnd = useMemo(() => {
    if (activeView === 'daily' || activeView === 'day') return selectedDate
    if (activeView === 'list') {
      return isPhone && mobileSingleDay ? selectedDate : addDays(selectedDate, 13)
    }
    if (activeView === 'week') return endOfWeek(selectedDate, { weekStartsOn: 1 })
    return endOfMonth(selectedDate)
  }, [activeView, isPhone, mobileSingleDay, selectedDate])

  const rangeKeyFrom = format(rangeStart, 'yyyy-MM-dd')
  const rangeKeyTo = format(rangeEnd, 'yyyy-MM-dd')
  const dateStr = format(selectedDate, 'yyyy-MM-dd')
  const nudgeScope = `${activeView}:${dateStr}`

  const { data: staffMembers, isLoading: loadingStaff, error: staffError } = useManagedStaff()
  // Nombre y slug de la tienda para el texto de WhatsApp y el deep-link.
  const { data: storeSettings } = useStoreSettings()
  const agendaQuery = useCalendarAgenda(rangeKeyFrom, rangeKeyTo)
  const blocksQuery = useAppointmentBlocks(rangeKeyFrom, rangeKeyTo)
  const isAgendaPaused =
    agendaQuery.fetchStatus === 'paused' && (agendaQuery.isPlaceholderData || !agendaQuery.data)
  const areBlocksPaused =
    blocksQuery.fetchStatus === 'paused' && (blocksQuery.isPlaceholderData || !blocksQuery.data)
  const isRangePaused = isAgendaPaused || areBlocksPaused
  const isRangeLoading =
    agendaQuery.isLoading ||
    blocksQuery.isLoading ||
    agendaQuery.isPlaceholderData ||
    blocksQuery.isPlaceholderData ||
    isRangePaused
  const hasAgendaLoadError = Boolean(
    agendaQuery.error && (!agendaQuery.data || agendaQuery.isPlaceholderData)
  )
  const hasBlocksLoadError = Boolean(
    blocksQuery.error && (!blocksQuery.data || blocksQuery.isPlaceholderData)
  )
  const timelineStatusMessage =
    hasAgendaLoadError || hasBlocksLoadError ? 'No se pudo cargar el rango actual.' : null
  // La agenda trae hasta un tope de paginas; si el servidor tiene mas turnos
  // en el rango, se avisa en vez de mostrar la lista como completa (F10-12).
  // Al cambiar de rango, React Query conserva el anterior como placeholder:
  // nunca se presenta bajo una fecha o etiqueta que ya no le corresponde.
  const agendaRange = agendaQuery.isPlaceholderData ? undefined : agendaQuery.data
  const truncatedAgenda =
    agendaRange && agendaRange.total > agendaRange.appointments.length
      ? { shown: agendaRange.appointments.length, total: agendaRange.total }
      : null
  const deleteBlock = useDeleteAppointmentBlock()
  const releaseAppointment = useReleaseAppointment()
  /** Huecos de la jornada partida que el dueno decidio ver a escala real. */
  const [expandedGaps, setExpandedGaps] = useState<ReadonlySet<string>>(() => new Set())

  const toggleGap = (key: string) =>
    setExpandedGaps((prev) => {
      const next = new Set(prev)
      if (!next.delete(key)) next.add(key)
      return next
    })
  const confirmAppointment = useConfirmAppointment()
  const completeAppointment = useCompleteAppointment()
  const markAbsentAppointment = useMarkAbsentAppointment()
  const cancelAppointment = useCancelAppointment()
  const transitionBusy =
    releaseAppointment.isPending ||
    cancelAppointment.isPending ||
    confirmAppointment.isPending ||
    completeAppointment.isPending ||
    markAbsentAppointment.isPending

  const blocksInRange = useMemo(() => {
    // El servidor ya manda solo los activos del rango (F4-07); el filtro de
    // is_active queda por si llega uno igual (FF-12).
    return (blocksQuery.isPlaceholderData ? [] : (blocksQuery.data ?? [])).filter((block) => {
      if (!block.is_active) return false
      const startsAt = new Date(block.starts_at)
      return startsAt >= startOfDay(rangeStart) && startsAt <= addDays(startOfDay(rangeEnd), 1)
    })
  }, [blocksQuery.data, blocksQuery.isPlaceholderData, rangeEnd, rangeStart])

  const blocksForSelectedDate = useMemo(() => {
    // `starts_at` es UTC: recortar sus 10 primeros caracteres daba el dia UTC,
    // asi que un bloqueo de 21:00 o mas tarde desaparecia del dia elegido.
    return blocksInRange.filter((block) => formatArgentinaDate(block.starts_at) === dateStr)
  }, [blocksInRange, dateStr])

  const unifiedEvents = useMemo<UnifiedCalendarEvent[]>(
    () =>
      buildUnifiedEvents({
        appointments: agendaRange?.appointments ?? [],
        blocks: blocksInRange,
        staffMembers,
        canViewCharges: canViewAppointmentCharges
      }),
    [agendaRange, blocksInRange, canViewAppointmentCharges, staffMembers]
  )

  const eventsByDay = useMemo(() => groupEventsByDay(unifiedEvents), [unifiedEvents])

  const eventsForSelectedDate = eventsByDay.get(dateStr) ?? NO_EVENTS
  const detailAppointment = detailAppointmentId
    ? (unifiedEvents.find(
        (event): event is Extract<UnifiedCalendarEvent, { type: 'appointment' | 'absence' }> =>
          event.id === detailAppointmentId && event.type !== 'block'
      ) ?? null)
    : null

  // Horario efectivo de cada profesional el dia elegido (FF-03): el suyo o,
  // sin ninguna franja cargada, el del local (D-20260929-01). `null` = todavia
  // no se sabe (la ficha del local no cargo): no se pinta nada.
  const weekday = mondayBasedWeekday(selectedDate)
  const hoursOfDay = useMemo(() => {
    const storeRanges = storeRangesFor(storeSettings?.business_hours, weekday)
    const byStaff = new Map(
      (staffMembers ?? []).map((staff) => [
        staff.id,
        workingRangesFor(staff.schedules, weekday, storeRanges)
      ])
    )
    return { storeRanges, byStaff }
  }, [staffMembers, storeSettings?.business_hours, weekday])

  /**
   * El rango visible es la union de los horarios de atencion (del local y de
   * cada profesional) y los eventos del dia. Acotar la grilla solo con los
   * horarios volveria a esconder lo que queda afuera: un turno movido a mano,
   * uno heredado de un horario viejo, un bloqueo cargado fuera de hora.
   */
  const dayGrid = useMemo(() => {
    const openRanges = [
      ...(hoursOfDay.storeRanges ?? []),
      ...[...hoursOfDay.byStaff.values()].flatMap((ranges) => ranges ?? [])
    ]

    const eventRanges = eventsForSelectedDate.flatMap((event) => {
      const eventRange = rangeFromInstants(toInstantIso(event.startsAt), toInstantIso(event.endsAt))
      return eventRange ? [eventRange] : []
    })

    return buildDayGrid([...openRanges, ...eventRanges], expandedGaps)
  }, [eventsForSelectedDate, expandedGaps, hoursOfDay])

  const appointmentCards = useMemo(() => {
    return eventsForSelectedDate
      .filter((event) => event.type !== 'block')
      .flatMap((event) => {
        const startIso = toInstantIso(event.startsAt)
        const placement = gridPlacement(
          dayGrid,
          startIso,
          toInstantIso(event.endsAt),
          MIN_APPOINTMENT_MINUTES
        )
        // Un turno sin instante legible no se dibuja: ubicarlo igual lo apila
        // sobre uno real. Queda reportado desde `gridPlacement`.
        if (!placement) return []
        return [{ ...event, ...placement, timeLabel: formatArgentinaTime(startIso) }]
      })
  }, [dayGrid, eventsForSelectedDate])

  const timelineEvents = useMemo(() => {
    return unifiedEvents.filter((event) => event.type === 'block' || event.type === 'absence')
  }, [unifiedEvents])

  const daysInRange = useMemo(() => {
    const days: Date[] = []
    let cursor = startOfDay(rangeStart)
    while (cursor <= rangeEnd) {
      days.push(cursor)
      cursor = addDays(cursor, 1)
    }
    return days
  }, [rangeEnd, rangeStart])

  const handleReleaseAppointment = async (event: UnifiedCalendarEvent) => {
    if (event.type === 'block') return
    const confirmed = await confirm(
      `¿Liberar el turno de ${event.title}? El enlace de pago pendiente también será vencido.`
    )
    if (!confirmed) return
    try {
      await releaseAppointment.mutateAsync(event.id)
      setMessage('Turno liberado correctamente')
    } catch (error: unknown) {
      setMessage(getErrorMessage(error, 'No se pudo liberar el turno'))
      // Un desfasaje de estado significa que la agenda en pantalla quedo vieja:
      // recargarla es parte de la solucion, no algo que el usuario deba deducir.
      if (isStateConflictError(error)) {
        void agendaQuery.refetch()
      }
    }
  }

  const handleCancelAppointment = async (event: UnifiedCalendarEvent) => {
    if (event.type === 'block') return
    // Siempre se confirma; si hay un cobro vivo, se avisa que vence (D-20260929-07).
    const liveChargeWarning =
      event.status === 'pending_payment'
        ? ' El cobro pendiente se va a vencer y su link de pago deja de servir.'
        : ''
    // Reservo sin email (propuesta por Mateo, 2026-10-16): no le llega ningun
    // aviso. Se dice antes y, despues de cancelar, se ofrece WhatsApp.
    const withoutEmail = event.clientHasEmail === false
    const noEmailWarning = withoutEmail ? ' Este turno no recibe avisos por email.' : ''
    // "Cancelar"/"Confirmar" en un dialogo que cancela era ambiguo (QA 2026-10-02).
    const confirmed = await confirm(
      `¿Cancelar el turno de ${event.title}?${liveChargeWarning}${noEmailWarning}`,
      {
        confirmLabel: 'Cancelar turno',
        cancelLabel: 'Volver'
      }
    )
    if (!confirmed) return
    try {
      await cancelAppointment.mutateAsync(event.id)
      setMessage('Turno cancelado')
      if (withoutEmail) {
        setNoEmailNudge({
          scope: nudgeScope,
          whatsappHref: buildWaMeUrl(
            event.clientPhone,
            buildCancellationMessage({
              clientName: event.title,
              serviceName: event.subtitle,
              startsAt: event.startsAt,
              storeName: storeSettings?.name ?? ''
            })
          )
        })
      }
    } catch (error: unknown) {
      setMessage(
        getErrorMessage(error, 'No se pudo cancelar el turno', {
          PERMISSION_DENIED: 'Solo podés cancelar los turnos de tu agenda.'
        })
      )
      if (isStateConflictError(error)) {
        void agendaQuery.refetch()
      }
    }
  }

  const handleAppointmentAction = async (
    event: UnifiedCalendarEvent,
    action: AppointmentAction
  ) => {
    if (event.type === 'block') return
    // El aviso de WhatsApp es del ultimo turno cancelado: otra accion lo quita.
    setNoEmailNudge(null)
    if (action === 'release') {
      await handleReleaseAppointment(event)
      return
    }
    if (action === 'cancel') {
      await handleCancelAppointment(event)
      return
    }
    if (action === 'reschedule') {
      setRescheduleTarget({
        id: event.id,
        clientName: event.title,
        serviceName: event.subtitle,
        staffName: event.staffName,
        startsAt: toInstantIso(event.startsAt)
      })
      return
    }
    const textos: Record<
      Exclude<AppointmentAction, 'release' | 'cancel' | 'reschedule'>,
      [string, string, string]
    > = {
      confirm: ['¿Confirmar el turno de', 'Turno confirmado', 'No se pudo confirmar el turno'],
      complete: [
        '¿Marcar como completado el turno de',
        'Turno completado',
        'No se pudo completar el turno'
      ],
      absent: ['¿Marcar como ausente a', 'Turno marcado como ausente', 'No se pudo marcar el turno']
    }
    const [pregunta, exito, fallo] = textos[action]
    if (!(await confirm(`${pregunta} ${event.title}?`))) return
    const mutation =
      action === 'confirm'
        ? confirmAppointment
        : action === 'complete'
          ? completeAppointment
          : markAbsentAppointment
    try {
      await mutation.mutateAsync(event.id)
      setMessage(exito)
    } catch (error: unknown) {
      setMessage(getErrorMessage(error, fallo))
      if (isStateConflictError(error)) {
        void agendaQuery.refetch()
      }
    }
  }

  const navigateDate = (direction: -1 | 1) => {
    hasExplicitDateSelection.current = true
    if (activeView === 'month') {
      const preferredDay = monthAnchorDay.current ?? selectedDate.getDate()
      monthAnchorDay.current = preferredDay
      setSelectedDate((prev) => {
        const targetMonth = addMonths(startOfMonth(prev), direction)
        return setDate(targetMonth, Math.min(preferredDay, endOfMonth(targetMonth).getDate()))
      })
      return
    }
    const days = activeView === 'week' ? 7 : 1
    hasExplicitDateSelection.current = true
    setSelectedDate((prev) => (direction < 0 ? subDays(prev, days) : addDays(prev, days)))
  }
  const goPrev = () => navigateDate(-1)
  const goNext = () => navigateDate(1)

  const handleDeactivateBlock = (blockId: string) => {
    void (async () => {
      try {
        await deleteBlock.mutateAsync(blockId)
        setMessage('Bloqueo desactivado')
      } catch (error: unknown) {
        setMessage(getErrorMessage(error, 'No se pudo desactivar'))
      }
    })()
  }

  const renderActions = (event: UnifiedCalendarEvent, compact: boolean) => {
    if (event.type !== 'appointment') return null
    return (
      <AppointmentActions
        status={event.status}
        hasStarted={event.startsAt <= new Date()}
        canRelease={canReleaseAppointments}
        canManage={canManageAppointments}
        canCancelOrReschedule={canCancelOrRescheduleOf(event.staffId)}
        busy={transitionBusy}
        readOnlyReason={readOnlyReason}
        compact={compact}
        onAction={(action) => {
          void handleAppointmentAction(event, action)
        }}
      />
    )
  }

  // El boton wa.me manual va en TODAS las vistas: la de dia lo habia perdido
  // (review 2026-09-11, LOW) y era justo la que usa el mostrador.
  const renderClientWhatsApp = (event: UnifiedCalendarEvent, compact: boolean) => {
    if (event.type !== 'appointment' || !event.clientPhone) return null
    return (
      <ClientWhatsAppButton
        phone={event.clientPhone}
        status={event.status}
        compact={compact}
        message={{
          clientName: event.title,
          serviceName: event.subtitle,
          staffName: event.staffName,
          startsAt: event.startsAt,
          storeName: storeSettings?.name ?? '',
          rebookUrl:
            storeSettings?.slug && event.serviceId
              ? buildRebookUrl(
                  window.location.origin,
                  storeSettings.slug,
                  event.serviceId,
                  event.staffId
                )
              : null
        }}
      />
    )
  }

  const renderEventPill = (
    event: UnifiedCalendarEvent,
    compact = false,
    isNext = false,
    interactiveRow = false
  ) => (
    <AgendaEventPill
      key={`${event.type}-${event.id}`}
      event={event}
      compact={compact}
      isNext={isNext}
      interactiveRow={interactiveRow}
      mobileDailyRow={interactiveRow && isPhone}
      onViewDetails={(selectedEvent) => {
        if (selectedEvent.type !== 'block') setDetailAppointmentId(selectedEvent.id)
      }}
      showActions
      actions={
        event.type === 'appointment' ? (
          <>
            {renderActions(event, compact)}
            {renderClientWhatsApp(event, compact)}
          </>
        ) : null
      }
    />
  )

  return (
    <div
      className={`${activeView === 'daily' ? 'space-y-3 md:space-y-6' : 'space-y-6'} duration-700`}
    >
      {confirmDialog}
      <AgendaToolbar
        view={activeView}
        todayKey={todayKey}
        mobileList={isPhone}
        mobileSingleDay={mobileSingleDay}
        onToggleMobileRange={() => setMobileSingleDay((singleDay) => !singleDay)}
        selectedDate={selectedDate}
        onToday={selectToday}
        onTomorrow={selectTomorrow}
        onDateChange={selectDateKey}
        onPrev={goPrev}
        onNext={goNext}
        onViewChange={changeView}
        onNewAppointment={() => setIsNewAppointmentOpen(true)}
        readOnlyReason={readOnlyReason}
      />

      {detailAppointment && (
        <AgendaAppointmentDetail
          event={detailAppointment}
          actions={
            <>
              {renderActions(detailAppointment, false)}
              {renderClientWhatsApp(detailAppointment, false)}
            </>
          }
          onClose={() => setDetailAppointmentId(null)}
        />
      )}

      <QueryErrorNotice
        error={agendaQuery.error ?? staffError ?? blocksQuery.error}
        message="No se pudo cargar la agenda."
      />

      {!isRangeLoading && truncatedAgenda && (
        <div
          role="status"
          className="p-4 rounded-[6px] text-sm font-bold"
          style={{
            background: colors2000s.status.warning.bg,
            border: `1px solid ${colors2000s.status.warning.border}`,
            color: colors2000s.status.warning.text
          }}
        >
          {truncatedAgendaMessage(
            truncatedAgenda.shown,
            truncatedAgenda.total,
            activeView,
            isPhone,
            mobileSingleDay
          )}
        </div>
      )}

      {message && (
        <div
          className="p-4 rounded-[6px] text-sm font-bold"
          style={{
            background: colors2000s.status.warning.bg,
            border: `1px solid ${colors2000s.status.warning.border}`,
            color: colors2000s.status.warning.text
          }}
        >
          {message}
        </div>
      )}

      {noEmailNudge?.scope === nudgeScope && (
        <NoEmailCancelNudge whatsappHref={noEmailNudge.whatsappHref} />
      )}

      {!isRangeLoading && activeView === 'day' && !hasAgendaLoadError && (
        <AgendaDayView
          staffMembers={staffMembers}
          loading={loadingStaff}
          dayGrid={dayGrid}
          hoursOfDay={hoursOfDay}
          blocks={blocksForSelectedDate}
          cards={appointmentCards}
          // Tocar un bloqueo abre su edicion (PATCH, 402 con la tienda suspendida).
          canManageBlocks={canManageBlocks && readOnlyReason === null}
          onToggleGap={toggleGap}
          onEditBlock={setBlockToEdit}
          renderControls={(event) => (
            <>
              {renderActions(event, true)}
              {renderClientWhatsApp(event, true)}
            </>
          )}
        />
      )}
      {!isRangeLoading && activeView === 'daily' && !hasAgendaLoadError && (
        <AgendaDailyList
          now={now}
          events={eventsForSelectedDate}
          renderEvent={(event, isNext) => renderEventPill(event, false, isNext, true)}
        />
      )}
      {isRangeLoading && (
        <div
          role="status"
          aria-live="polite"
          className="rounded-[6px] p-6 text-sm font-bold"
          style={{
            background: colors2000s.bg.button,
            border: `1px solid ${colors2000s.border.light}`,
            color: colors2000s.text.secondary
          }}
        >
          {isRangePaused
            ? 'Sin conexión: los datos de este rango todavía no están disponibles.'
            : 'Actualizando la agenda para este rango…'}
        </div>
      )}
      {!isRangeLoading && !hasAgendaLoadError && activeView === 'week' && (
        <AgendaRangeGrid
          days={daysInRange}
          eventsByDay={eventsByDay}
          compact={false}
          renderEvent={renderEventPill}
        />
      )}
      {!isRangeLoading && !hasAgendaLoadError && activeView === 'month' && (
        <AgendaRangeGrid
          days={daysInRange}
          eventsByDay={eventsByDay}
          compact
          renderEvent={renderEventPill}
        />
      )}
      {!isRangeLoading && !hasAgendaLoadError && activeView === 'list' && (
        <AgendaListView
          eventsByDay={eventsByDay}
          selectedDateKey={dateStr}
          rangeKey={`${rangeKeyFrom}:${rangeKeyTo}`}
          renderEvent={(event) => renderEventPill(event)}
        />
      )}

      <div
        className={`grid gap-6 ${canManageBlocks && !isRangeLoading ? 'xl:grid-cols-[1.05fr_0.95fr]' : ''}`}
      >
        <BlocksPanel
          key={blockToEdit?.public_id ?? 'new'}
          staffMembers={staffMembers}
          dateStr={dateStr}
          canManageBlocks={canManageBlocks}
          canCancelAffected={canCancelAffected}
          editTarget={blockToEdit}
          onDoneEditing={() => setBlockToEdit(null)}
          onMessage={setMessage}
        />

        {!isRangeLoading && (
          <AbsencesTimeline
            events={timelineEvents}
            canManageBlocks={canManageBlocks}
            onEdit={setBlockToEdit}
            onDeactivate={handleDeactivateBlock}
            statusMessage={timelineStatusMessage}
            readOnlyReason={readOnlyReason}
          />
        )}
      </div>
      {isNewAppointmentOpen && (
        <NewAppointmentModal
          onClose={() => setIsNewAppointmentOpen(false)}
          defaultDate={selectedDate}
          isProfessional={user?.role === ROLE_PROFESSIONAL}
        />
      )}
      {rescheduleTarget && (
        <RescheduleAppointmentDialog
          appointment={rescheduleTarget}
          isAdmin={canReleaseAppointments}
          onClose={() => setRescheduleTarget(null)}
          onDone={(text) => {
            focusAgendaAfterReschedule.current = true
            setDetailAppointmentId(null)
            setRescheduleTarget(null)
            setMessage(text)
          }}
          onStateConflict={() => {
            void agendaQuery.refetch()
          }}
        />
      )}
    </div>
  )
}
