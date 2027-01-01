import { appointmentNotice } from './appointmentNotice'

const base = {
  typedEmail: '',
  selected: null,
  isKnownToBeNew: false,
  isUnknown: false,
  isPast: false
}
const ana = { email: 'ana@example.com' }

it.each([
  ['nada cargado', {}, null],
  ['ficha con email', { selected: ana }, /van a ana@example.com$/],
  ['ficha sin email real', { selected: { email: null } }, /no tiene email/],
  ['tipeado sobre la ficha', { selected: ana, typedEmail: ' x@y.com ' }, /van a x@y.com$/],
  ['tipeado a medias', { selected: ana, typedEmail: 'x@y' }, null],
  ['tipeado tecnico', { typedEmail: '11@store1.noreply' }, /no recibe avisos/],
  ['cliente nuevo sin email', { isKnownToBeNew: true }, /^Sin email/],
  ['sin permiso para buscar', { isUnknown: true }, /^Si ya es cliente/],
  ['horario pasado', { selected: ana, isPast: true }, /^No se envían avisos/]
])('%s', (_caso, extra, esperado) => {
  const texto = appointmentNotice({ ...base, ...extra })
  if (esperado === null) expect(texto).toBeNull()
  else expect(texto).toMatch(esperado)
})
