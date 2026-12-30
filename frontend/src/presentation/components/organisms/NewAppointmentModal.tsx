import React, { useId, useRef } from 'react'

import { Calendar, Clock, FileText, Loader2, Mail, Phone, Sparkles, User, X } from 'lucide-react'

import { useDialogFocus } from '@presentation/hooks/useDialogFocus'
import { useNewAppointmentForm } from '@presentation/hooks/useNewAppointmentForm'

import { AppointmentField, appointmentFieldClass } from './newAppointment/AppointmentField'
import { ClientLookup } from './newAppointment/ClientLookup'
import { FreeTimes } from './newAppointment/FreeTimes'
import { OptionalField } from './newAppointment/OptionalField'
import { buttonStyles2000s, colors2000s } from '../../../theme/colors'
import { create2000sModalInputStyle, create2000sModalSurfaceStyle } from '../../lib/surfaceStyles'
import { FormErrorAlert } from '../molecules/FormErrorAlert'
import { QuerySectionFeedback } from '../molecules/QuerySectionFeedback'

interface NewAppointmentModalProps {
  onClose: () => void
  defaultDate?: Date
  /**
   * El profesional solo carga turnos en su propia agenda: el backend le
   * responde 403 con otro `staff_id` y, sin ninguno, le asigna el suyo.
   */
  isProfessional?: boolean
}

type AppointmentForm = ReturnType<typeof useNewAppointmentForm>

const inputStyle = create2000sModalInputStyle()

const ClientSection: React.FC<{
  client: AppointmentForm['client']
  phoneRef: React.RefObject<HTMLInputElement | null>
  nameRef: React.RefObject<HTMLInputElement | null>
}> = ({ client, phoneRef, nameRef }) => (
  <>
    <div className="space-y-2">
      <AppointmentField icon={<Phone size={14} aria-hidden="true" />} label="Teléfono">
        <input
          ref={phoneRef}
          type="tel"
          autoComplete="off"
          value={client.phone}
          onChange={(e) => client.changePhone(e.target.value)}
          className={appointmentFieldClass}
          style={inputStyle}
          placeholder="Ej: 11 5555 0101"
          maxLength={30}
          required
        />
      </AppointmentField>
      {client.canSearch && (
        <ClientLookup
          client={client}
          onFocusPhone={() => phoneRef.current?.focus()}
          onFocusName={() => nameRef.current?.focus()}
        />
      )}
    </div>
    <AppointmentField icon={<User size={14} aria-hidden="true" />} label="Nombre del cliente">
      <input
        ref={nameRef}
        autoComplete="off"
        value={client.name}
        onChange={(e) => client.setName(e.target.value)}
        // El turno usa el nombre de la ficha: editarlo aca no tendria efecto.
        readOnly={Boolean(client.selected?.name)}
        className={`${appointmentFieldClass} read-only:cursor-default`}
        style={inputStyle}
        placeholder="Ej: Juan Pérez"
        required
      />
    </AppointmentField>
  </>
)

const ServiceSection: React.FC<{ form: AppointmentForm; isProfessional: boolean }> = ({
  form,
  isProfessional
}) => (
  <>
    <QuerySectionFeedback
      loading={false}
      loadingMessage=""
      error={form.services.error ?? form.staff.error}
      errorMessage="No pudimos cargar los servicios o profesionales."
      isFetching={form.services.isFetching || form.staff.isFetching}
      onRetry={() => Promise.all([form.services.refetch(), form.staff.refetch()])}
    />
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
      <AppointmentField label="Servicio">
        <select
          value={form.values.serviceId}
          onChange={(e) => form.setServiceId(e.target.value)}
          className={appointmentFieldClass}
          style={inputStyle}
          required
        >
          <option value="">
            {form.services.isLoading ? 'Cargando servicios…' : 'Seleccionar servicio...'}
          </option>
          {form.activeServices.map((service) => (
            <option key={service.id} value={service.id}>
              {service.name}
            </option>
          ))}
        </select>
      </AppointmentField>
      {!isProfessional && (
        <AppointmentField icon={<Sparkles size={14} aria-hidden="true" />} label="Profesional">
          <select
            value={form.values.staffId}
            onChange={(e) => form.setStaffId(e.target.value)}
            className={appointmentFieldClass}
            style={inputStyle}
          >
            <option value="">Cualquiera</option>
            {form.qualifiedStaff.map((member) => (
              <option key={member.id} value={member.id}>
                {member.displayName}
              </option>
            ))}
          </select>
        </AppointmentField>
      )}
    </div>
  </>
)

const ScheduleSection: React.FC<{ form: AppointmentForm }> = ({ form }) => (
  <div className="space-y-3">
    <div className="grid grid-cols-1 gap-4 min-[380px]:grid-cols-2">
      <AppointmentField icon={<Calendar size={14} aria-hidden="true" />} label="Fecha">
        <input
          type="date"
          value={form.values.date}
          onChange={(e) => form.setDate(e.target.value)}
          className={`${appointmentFieldClass} !px-3`}
          style={inputStyle}
          required
        />
      </AppointmentField>
      <AppointmentField icon={<Clock size={14} aria-hidden="true" />} label="Hora">
        <input
          type="time"
          value={form.values.time}
          onChange={(e) => form.setTime(e.target.value)}
          className={`${appointmentFieldClass} !px-3`}
          style={inputStyle}
          required
        />
      </AppointmentField>
    </div>
    {form.showFreeTimes && (
      <FreeTimes
        key={`${form.values.serviceId}-${form.values.date}`}
        times={form.freeTimes}
        selectedTime={form.values.time}
        loading={form.availability.isFetching}
        failed={form.availability.isError}
        onSelect={form.setTime}
      />
    )}
  </div>
)

const OptionalSection: React.FC<{ form: AppointmentForm }> = ({ form }) => (
  <div className="space-y-4">
    <p
      role="status"
      className="break-words text-sm font-bold empty:hidden"
      style={{ color: colors2000s.text.secondary }}
    >
      {form.notice}
    </p>
    <OptionalField openLabel="Agregar email">
      <AppointmentField
        icon={<Mail size={14} aria-hidden="true" />}
        label="Email para avisos de este turno"
      >
        <input
          type="email"
          autoFocus
          autoComplete="off"
          value={form.values.email}
          onChange={(e) => form.setEmail(e.target.value)}
          className={appointmentFieldClass}
          style={inputStyle}
          placeholder="juan@email.com"
        />
      </AppointmentField>
    </OptionalField>
    <OptionalField openLabel="Agregar notas">
      <AppointmentField icon={<FileText size={14} aria-hidden="true" />} label="Notas">
        <textarea
          autoFocus
          value={form.values.notes}
          onChange={(e) => form.setNotes(e.target.value)}
          className={`${appointmentFieldClass} min-h-[80px] resize-none`}
          style={inputStyle}
          placeholder="¿Algo que el negocio deba saber?"
        />
      </AppointmentField>
    </OptionalField>
  </div>
)

const actionClass =
  'min-h-12 rounded font-black text-base disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]'

const FormFooter: React.FC<{ form: AppointmentForm }> = ({ form }) => (
  <div
    className="flex-shrink-0 space-y-2 border-t px-4 pt-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] sm:px-6"
    style={{ background: colors2000s.bg.disabled, borderColor: colors2000s.border.default }}
  >
    {form.missing.length > 0 && (
      <p
        id="new-appointment-missing"
        className="text-sm font-bold"
        style={{ color: colors2000s.text.secondary }}
      >
        Falta completar: {form.missing.join(', ')}.
      </p>
    )}
    <div className="flex gap-3">
      <button
        type="button"
        onClick={form.requestClose}
        disabled={form.loading}
        className={`${actionClass} px-4 sm:px-8`}
        style={buttonStyles2000s.default}
      >
        {form.unresolved ? 'Ver la Agenda' : 'Cancelar'}
      </button>
      <button
        type="submit"
        disabled={form.loading || form.missing.length > 0}
        aria-describedby={form.missing.length > 0 ? 'new-appointment-missing' : undefined}
        className={`${actionClass} flex flex-1 items-center justify-center gap-2`}
        style={buttonStyles2000s.selected}
      >
        {form.loading && <Loader2 size={18} className="animate-spin" aria-hidden="true" />}
        {form.loading ? 'Creando turno…' : form.unresolved ? 'Reintentar' : 'Crear Turno'}
      </button>
    </div>
  </div>
)

export const NewAppointmentModal: React.FC<NewAppointmentModalProps> = ({
  onClose,
  defaultDate,
  isProfessional = false
}) => {
  const titleId = useId()
  const dialogRef = useRef<HTMLDivElement>(null)
  const phoneRef = useRef<HTMLInputElement>(null)
  const nameRef = useRef<HTMLInputElement>(null)
  const form = useNewAppointmentForm({ onClose, defaultDate, isProfessional })
  useDialogFocus(dialogRef, phoneRef, form.requestClose)

  return (
    <div className="fixed inset-0 z-[100] flex items-end justify-center sm:items-center sm:p-4">
      <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" onClick={form.requestClose} />
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        className="relative flex max-h-[100dvh] w-full max-w-2xl flex-col overflow-hidden rounded-t-md shadow-2xl focus:outline-none sm:max-h-[90dvh] sm:rounded-md"
        style={create2000sModalSurfaceStyle()}
      >
        <div
          className="flex flex-shrink-0 items-center justify-between gap-3 px-4 py-3 sm:px-6"
          style={{ background: colors2000s.bg.disabled }}
        >
          <h2
            id={titleId}
            className="text-xl font-black"
            style={{ color: colors2000s.text.primary }}
          >
            Nuevo turno
          </h2>
          <button
            onClick={form.requestClose}
            disabled={form.loading}
            type="button"
            aria-label="Cerrar nuevo turno"
            className="flex h-11 w-11 flex-shrink-0 items-center justify-center"
            style={buttonStyles2000s.default}
          >
            <X size={18} aria-hidden="true" />
          </button>
        </div>

        <form onSubmit={form.handleSubmit} className="flex min-h-0 flex-1 flex-col">
          <div className="min-h-0 flex-1 space-y-5 overflow-y-auto overscroll-contain p-4 sm:p-6">
            <FormErrorAlert message={form.error} />
            {/* Lo que se cambiara con el envio en curso se perderia al cerrar; sin
                saber si el turno quedo creado, cambiarlo seria pedir otro. */}
            <fieldset disabled={form.loading || form.unresolved} className="min-w-0 space-y-5">
              <ClientSection client={form.client} phoneRef={phoneRef} nameRef={nameRef} />
              <ServiceSection form={form} isProfessional={isProfessional} />
              <ScheduleSection form={form} />
              <OptionalSection form={form} />
            </fieldset>
          </div>
          <FormFooter form={form} />
        </form>
      </div>
      {form.confirmDialog}
    </div>
  )
}
