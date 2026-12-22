import { currentArgentinaDateKey, dateFromAgendaKey, formatAgendaDateLabel } from './agendaDate'

describe('agendaDate', () => {
  it('resolves the business date across midnight in Argentina rather than UTC', () => {
    expect(currentArgentinaDateKey(new Date('2026-09-20T02:30:00.000Z'))).toBe('2026-09-19')
    expect(currentArgentinaDateKey(new Date('2026-09-20T03:00:00.000Z'))).toBe('2026-09-20')
  })

  it('parses a calendar date at local noon and rejects invalid calendar days', () => {
    expect(dateFromAgendaKey('2026-09-22')?.getHours()).toBe(12)
    expect(dateFromAgendaKey('2026-02-30')).toBeNull()
  })

  it('formats a full Spanish date with weekday and year', () => {
    expect(formatAgendaDateLabel('2026-09-22')).toBe('martes 22 de septiembre de 2026')
  })
})
