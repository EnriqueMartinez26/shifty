import { statusStyle } from './appointmentStatusStyle'

describe('statusStyle', () => {
  it('uses the requested whole-card colors for confirmed, pending and cancelled bookings', () => {
    expect(statusStyle('confirmed').background).toBe('#DCF5E1')
    expect(statusStyle('pending').background).toBe('#FFE6C7')
    expect(statusStyle('cancelled').background).toBe('#FFDADA')
  })

  it('keeps other known states distinct and does not map unknown states to confirmed', () => {
    const backgrounds = [
      'confirmed',
      'pending',
      'pending_payment',
      'cancelled',
      'completed',
      'absent',
      'expired'
    ].map((status) => statusStyle(status).background)
    expect(new Set(backgrounds).size).toBe(backgrounds.length)
    expect(statusStyle('awaiting_review').background).not.toBe(statusStyle('confirmed').background)
  })

  it('keeps the fallback neutral for unknown states', () => {
    expect(statusStyle('unknown')).toEqual({
      accent: '#67727D',
      background: '#F1F3F5',
      text: '#303943'
    })
  })
})
