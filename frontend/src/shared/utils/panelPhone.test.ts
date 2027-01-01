import { isSamePanelClient, matchClientPhone, storedPhoneDigits } from './panelPhone'
import casos from './panelPhone.cases.json'

// Los mismos casos corren contra el servidor en
// backend/tests/integration/test_paridad_telefono_con_el_front.py.
describe('isSamePanelClient', () => {
  it.each(casos.identidad)('$caso: $same', ({ typed, stored, same }) => {
    expect(isSamePanelClient(typed, stored)).toBe(same)
  })
})

describe('storedPhoneDigits', () => {
  it.each(casos.ficha)('$caso', ({ stored, digits }) => {
    expect(storedPhoneDigits(stored)).toBe(digits)
  })
})

describe('matchClientPhone', () => {
  it.each([
    ['+54 9 11 5555-0001', '011.15.5555.0001', 'same'],
    ['11 5555-0001', '5491155550001', 'likely'],
    ['5491155550001', '1155550001', 'likely'],
    ['011 5555-0001', '5491155550001', 'likely'],
    ['+54 11 5555-0001', '011 15 5555-0001', 'likely'],
    ['5555-0001', '5491155550001', 'partial'],
    ['15 5555-0001', '5491155550001', 'partial'],
    ['00 54 9 11 5555-0001', '5491155550001', 'partial'],
    ['5491155550001', '1155550001 int 2', null],
    ['1155550001', '1155550001 int 2', 'partial'],
    // Termina igual, pero es otra area: otra persona.
    ['11 5555-0001', '5493415550001', null],
    ['555 0002', '5491155550001', null]
  ])('%s contra %s es %s', (typed, stored, expected) => {
    expect(matchClientPhone(typed, stored)).toBe(expected)
  })
})
