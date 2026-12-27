import { colors2000s } from '../../theme/colors'

interface StatusStyle {
  accent: string
  background: string
  text: string
}

/** Whole-card colors and readable foregrounds for known and unknown states. */
const { unknown: UNKNOWN_STATUS_STYLE, ...KNOWN_STATUS_STYLES } = colors2000s.appointmentStatus
const STATUS_STYLES: Record<string, StatusStyle> = KNOWN_STATUS_STYLES

export const statusStyle = (status: string): StatusStyle =>
  STATUS_STYLES[status] ?? UNKNOWN_STATUS_STYLE
