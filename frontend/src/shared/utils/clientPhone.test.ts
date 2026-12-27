import { clientPhoneSearchTerm, matchClientPhone, isValidClientPhone } from './clientPhone'

// Mismo criterio que core/validation.py::normalize_client_phone.
describe('isValidClientPhone', () => {
  it.each(['1155550101', '11 5555-0101', '+54 (11) 5555-0101', '123456'])('acepta %s', (phone) => {
    expect(isValidClientPhone(phone)).toBe(true)
  })

  it.each([
    ['vacio', ''],
    ['QA: tres digitos', '123'],
    ['cinco digitos con separadores', '1-2-3-4-5'],
    ['letras', '11 5555 ABCD'],
    ['punto', '11.5555.0101'],
    ['mas de 30 caracteres', '1'.repeat(31)]
  ])('rechaza %s', (_caso, phone) => {
    expect(isValidClientPhone(phone)).toBe(false)
  })
})

describe('matchClientPhone', () => {
  it.each([
    ['+54 9 11 5555-0001', '5491155550001', 'same'],
    ['11 5555-0001', '5491155550001', 'same'],
    ['011 15 5555-0001', '5491155550001', 'same'],
    ['5491155550001', '1155550001', 'same'],
    ['5555-0001', '5491155550001', 'partial'],
    ['15 5555-0001', '5491155550001', 'partial'],
    // Termina igual, pero es otra area: otra persona.
    ['11 5555-0001', '5493415550001', null],
    ['555 0002', '5491155550001', null]
  ])('%s contra %s es %s', (typed, stored, expected) => {
    expect(matchClientPhone(typed, stored)).toBe(expected)
  })

  it('busca por el final del numero, que no cambia con 54, 9, 0 ni 15', () => {
    for (const typed of ['+54 9 11 5555-0001', '011 15 5555-0001', '5555-0001']) {
      expect(clientPhoneSearchTerm(typed)).toBe('550001')
    }
  })
})
