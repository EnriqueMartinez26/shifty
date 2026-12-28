import {
  clientPhoneSearchTerm,
  isSameClientIdentity,
  isValidClientPhone,
  matchClientPhone
} from './clientPhone'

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

// Mismo criterio que core/panel_phone.py: con estos el servidor usa la ficha.
describe('isSameClientIdentity', () => {
  it.each([
    ['011 15 5555-0001', '+54 9 11 5555-0001', true],
    ['0381155551234', '5493815551234', true],
    ['381 15 555-1234', '+54 9 381 555-1234', true],
    ['02966 15 412345', '5492966412345', true],
    ['+54 9 11 5555-0001', '011.15.5555.0001', true],
    ['1155550001', '1155550001', true],
    // Diez digitos o un fijo pueden ser otra persona: lo decide quien carga.
    ['11 5555-0001', '5491155550001', false],
    ['011 5555-0001', '5491155550001', false],
    ['+54 11 5555-0001', '5491155550001', false],
    ['011 15 5555-0002', '5491155550001', false]
  ])('%s contra %s: %s', (typed, stored, expected) => {
    expect(isSameClientIdentity(typed, stored)).toBe(expected)
    expect(isSameClientIdentity(stored, typed)).toBe(expected)
  })
})
