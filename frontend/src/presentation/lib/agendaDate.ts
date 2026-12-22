const ARGENTINA_TIME_ZONE = 'America/Argentina/Buenos_Aires'

const dateKeyParts = (key: string): [number, number, number] | null => {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(key)
  if (!match) return null
  const year = Number(match[1])
  const month = Number(match[2])
  const day = Number(match[3])
  const check = new Date(Date.UTC(year, month - 1, day))
  if (
    check.getUTCFullYear() !== year ||
    check.getUTCMonth() !== month - 1 ||
    check.getUTCDate() !== day
  ) {
    return null
  }
  return [year, month, day]
}

export const dateFromAgendaKey = (key: string): Date | null => {
  const parts = dateKeyParts(key)
  return parts ? new Date(parts[0], parts[1] - 1, parts[2], 12) : null
}

export const currentArgentinaDateKey = (now = new Date()): string => {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: ARGENTINA_TIME_ZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit'
  }).formatToParts(now)
  const value = (type: Intl.DateTimeFormatPartTypes) =>
    parts.find((part) => part.type === type)?.value ?? ''
  return `${value('year')}-${value('month')}-${value('day')}`
}

export const formatAgendaDateLabel = (key: string): string => {
  const parts = dateKeyParts(key)
  if (!parts) return 'Fecha no disponible'
  const date = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2], 12))
  const weekday = new Intl.DateTimeFormat('es-AR', {
    weekday: 'long',
    timeZone: 'UTC'
  }).format(date)
  const month = new Intl.DateTimeFormat('es-AR', {
    month: 'long',
    timeZone: 'UTC'
  }).format(date)
  return `${weekday} ${parts[2]} de ${month} de ${parts[0]}`
}
