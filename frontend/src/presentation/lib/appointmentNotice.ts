import { isDeliverableEmail } from '@shared/utils/deliverableEmail'

interface AppointmentNoticeInput {
  /** Email tipeado para este turno: manda sobre el de la ficha. */
  typedEmail: string
  /** Ficha elegida; su email ya viene sin los tecnicos (`.noreply`). */
  selected: { email: string | null } | null
  /** Se busco el telefono y no quedo ninguna ficha por elegir. */
  isKnownToBeNew: boolean
  /** Nadie pudo decir si el telefono ya es de un cliente. */
  isUnknown: boolean
  isPast: boolean
}

/**
 * A donde van los avisos del turno, con la regla de `book_for_client`: el email
 * tipeado, si no el de la ficha, y nada si el horario ya paso. null: todavia
 * no se puede decir.
 */
export const appointmentNotice = ({
  typedEmail,
  selected,
  isKnownToBeNew,
  isUnknown,
  isPast
}: AppointmentNoticeInput): string | null => {
  if (isPast) return 'No se envían avisos: ese horario ya pasó.'
  const email = typedEmail.trim()
  if (email) {
    if (!/^\S+@\S+\.\S+$/.test(email)) return null
    return isDeliverableEmail(email)
      ? `Los avisos de este turno van a ${email}`
      : 'Ese email no recibe avisos.'
  }
  if (selected) {
    return selected.email
      ? `Los avisos de este turno van a ${selected.email}`
      : 'Este cliente no tiene email: no le llegan avisos.'
  }
  if (isKnownToBeNew) return 'Sin email, el cliente no recibe avisos.'
  if (isUnknown) return 'Si ya es cliente, los avisos van al email de su ficha.'
  return null
}
