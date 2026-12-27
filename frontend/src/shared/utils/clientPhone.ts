import { normalizePhoneForWhatsApp } from './whatsAppPhone'

/**
 * Espejo de `core/validation.py::normalize_client_phone` y del
 * `client_phone: Field(min_length=6, max_length=30)` de la reserva publica:
 * solo digitos y separadores (espacio, guion, parentesis, +), al menos 6
 * digitos, hasta 30 caracteres. Antes el front aceptaba cualquier texto no
 * vacio y el 422 se leia como "el horario podria estar ocupado" (QA
 * 2026-10-02).
 */
const CLIENT_PHONE_MIN_DIGITS = 6
const CLIENT_PHONE_MAX_LENGTH = 30

/** El telefono como lo guarda el alta de turnos: sin separadores ni `+`. */
export const clientPhoneDigits = (raw: string): string => raw.trim().replace(/[\s\-()+]/g, '')

export const isValidClientPhone = (raw: string): boolean => {
  const value = raw.trim()
  if (value.length < CLIENT_PHONE_MIN_DIGITS || value.length > CLIENT_PHONE_MAX_LENGTH) return false
  const digits = clientPhoneDigits(value)
  return /^\d+$/.test(digits) && digits.length >= CLIENT_PHONE_MIN_DIGITS
}

export const CLIENT_PHONE_HINT =
  'Ingresá un teléfono con al menos 6 dígitos (podés usar espacios, guiones, paréntesis o +).'

/**
 * Termino para buscar un telefono en el servidor, que compara digitos con
 * "contiene" y no unifica 54, 9, 0 ni 15. El final del numero no cambia con
 * esos prefijos: seis digitos es el abonado argentino mas corto.
 */
export const clientPhoneSearchTerm = (raw: string): string =>
  clientPhoneDigits(raw).slice(-CLIENT_PHONE_MIN_DIGITS)

const ARGENTINA_CODE = '54'
const NATIONAL_LENGTH = 10

/** Numero nacional si se lee como argentino, el internacional si no; null si no se puede leer. */
const subscriberNumber = (raw: string): string | null => {
  const international = normalizePhoneForWhatsApp(raw)
  if (!international) return null
  return international.startsWith(ARGENTINA_CODE)
    ? international.slice(-NATIONAL_LENGTH)
    : international
}

export type ClientPhoneMatch = 'same' | 'partial'

/**
 * Compara lo tipeado con el telefono de una ficha. `same`: el mismo numero,
 * aunque este escrito distinto. `partial`: lo tipeado es un pedazo de ese
 * telefono; no alcanza para decir que es la misma persona. `null`: otro numero.
 */
export const matchClientPhone = (typed: string, stored: string): ClientPhoneMatch | null => {
  const typedDigits = clientPhoneDigits(typed)
  const storedDigits = clientPhoneDigits(stored)
  if (typedDigits === storedDigits) return 'same'
  const typedNumber = subscriberNumber(typed)
  const storedNumber = subscriberNumber(stored)
  if (typedNumber && storedNumber) return typedNumber === storedNumber ? 'same' : null
  return storedDigits.includes(typedDigits) || storedDigits.endsWith(clientPhoneSearchTerm(typed))
    ? 'partial'
    : null
}
