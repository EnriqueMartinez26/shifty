import { clientPhoneDigits, clientPhoneSearchTerm } from './clientPhone'
import areaCodes from './panelPhone.areaCodes.json'

/**
 * Que telefonos son el mismo celular para el PANEL: port de
 * `backend/core/panel_phone.py`, que es quien decide que ficha usa el alta. No
 * es `whatsAppPhone.ts`, que toma por celular cualquier numero de diez digitos.
 *
 * Los casos viven en `panelPhone.cases.json` y los corre tambien
 * `backend/tests/integration/test_paridad_telefono_con_el_front.py`, junto con
 * la lista de codigos de area: si cambia la regla, cambian los dos lados.
 */
const AREA_CODES: ReadonlySet<string> = new Set(areaCodes.join(' ').split(' '))
const AREA_LENGTHS = [2, 3, 4]
const MOBILE = '549'
const LOCAL_MOBILE = '15'
const NATIONAL_LENGTH = 10
// Lo que puede ir delante de area + 15 + abonado.
const PREFIXES = ['0', '', '54', MOBILE]
const MIN_DIGITS = 6
// E.164: con mas digitos hay mas de un numero.
const MAX_DIGITS = 15
// `_SQL_PHONE_SEPARATORS` del backend: lo que se saca de un telefono guardado.
// La barra, la coma y el numeral no estan: separan dos telefonos o un interno.
const STORED_SEPARATORS = new RegExp(
  '[ \\-()+.\\t\\u00a0\\u202f\\u2010\\u2011\\u2013\\u2014\\u200e\\u202a\\u202c\\u2066\\u2069]',
  'g'
)

const areaLengths = (number: string): number[] =>
  AREA_LENGTHS.filter((size) => AREA_CODES.has(number.slice(0, size)))

/** Area + abonado si `digits` es un celular completo; null si no. */
const nationalMobile = (digits: string): string | null => {
  if (digits.length === MOBILE.length + NATIONAL_LENGTH && digits.startsWith(MOBILE)) {
    const national = digits.slice(MOBILE.length)
    return areaLengths(national).length > 0 ? national : null
  }
  for (const prefix of PREFIXES) {
    const size = prefix.length + NATIONAL_LENGTH + LOCAL_MOBILE.length
    if (digits.length !== size || !digits.startsWith(prefix)) continue
    const rest = digits.slice(prefix.length)
    const area = areaLengths(rest).find((length) => rest.startsWith(LOCAL_MOBILE, length))
    if (area) return rest.slice(0, area) + rest.slice(area + LOCAL_MOBILE.length)
  }
  return null
}

const panelPhoneKey = (digits: string): string => {
  const national = nationalMobile(digits)
  return national ? MOBILE + national : digits
}

const withoutSeparators = (stored: string): string => stored.replace(STORED_SEPARATORS, '')

/** Si el alta usa esa ficha aunque no se la elija. */
export const isSamePanelClient = (typed: string, stored: string): boolean =>
  panelPhoneKey(clientPhoneDigits(typed)) === panelPhoneKey(withoutSeparators(stored))

/**
 * Los digitos de una ficha para mandarlos en el alta (`client_phone_text`).
 * null: no es claramente UN telefono (un interno, dos numeros) y el alta
 * rechaza esa ficha; se corrige en Usuarios.
 */
export const storedPhoneDigits = (stored: string): string | null => {
  // `str.split()` de Python no saca U+FEFF; `\s` de JavaScript si.
  const digits = withoutSeparators(stored.replace(/[^\S\ufeff]/g, ''))
  return /^\d+$/.test(digits) && digits.length >= MIN_DIGITS && digits.length <= MAX_DIGITS
    ? digits
    : null
}

/** Area + abonado de un numero argentino completo, sea o no celular; null si no se sabe. */
const nationalNumber = (digits: string): string | null => {
  const national = nationalMobile(digits) ?? digits.replace(/^(?:54|0)(?=\d{10}$)/, '')
  return national.length === NATIONAL_LENGTH && areaLengths(national).length > 0 ? national : null
}

export type ClientPhoneMatch = 'same' | 'likely' | 'partial'

/**
 * Compara lo tipeado con el telefono de una ficha.
 * - `same`: para el servidor es el mismo telefono; va a usar esa ficha.
 * - `likely`: la misma area y abonado, pero a uno le falta la marca de celular
 *   ("11 5555-0001"): puede ser otra persona y lo decide quien carga.
 * - `partial`: comparten el final; solo una sugerencia.
 * - `null`: otro numero.
 */
export const matchClientPhone = (typed: string, stored: string): ClientPhoneMatch | null => {
  if (isSamePanelClient(typed, stored)) return 'same'
  const typedDigits = clientPhoneDigits(typed)
  const storedDigits = withoutSeparators(stored)
  const typedNumber = nationalNumber(typedDigits)
  const storedNumber = nationalNumber(storedDigits)
  if (typedNumber && storedNumber) return typedNumber === storedNumber ? 'likely' : null
  return storedDigits.includes(typedDigits) || storedDigits.endsWith(clientPhoneSearchTerm(typed))
    ? 'partial'
    : null
}
