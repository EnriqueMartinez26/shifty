interface StatusStyle {
  accent: string
  background: string
  text: string
}

/** Whole-card colors and readable foregrounds for known and unknown states. */
const STATUS_STYLES: Record<string, StatusStyle> = {
  confirmed: { accent: '#31834B', background: '#DCF5E1', text: '#153B20' },
  pending: { accent: '#A55A00', background: '#FFE6C7', text: '#4A2900' },
  pending_payment: { accent: '#9B5B00', background: '#FFF0D5', text: '#452800' },
  cancelled: { accent: '#B64848', background: '#FFDADA', text: '#4C1D1D' },
  completed: { accent: '#39775A', background: '#DDF1E7', text: '#183C2B' },
  absent: { accent: '#9B4545', background: '#F9E1DC', text: '#451D1D' },
  expired: { accent: '#65717D', background: '#E7EBEF', text: '#28333D' }
}

const UNKNOWN_STATUS_STYLE: StatusStyle = {
  accent: '#67727D',
  background: '#F1F3F5',
  text: '#303943'
}

export const statusStyle = (status: string): StatusStyle =>
  STATUS_STYLES[status] ?? UNKNOWN_STATUS_STYLE
