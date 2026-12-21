import { safeReturnPath } from './returnPath'

/**
 * 2026-09-28 (FF-36, D-20260928-06). Sintoma: al vencer la sesion el login
 * mandaba siempre a la ruta por defecto y se perdia donde estaba. Volver a
 * `from` sin filtrarlo seria un open redirect; estos casos fijan el filtro.
 */
describe('safeReturnPath', () => {
  it.each([
    ['//evil.com'],
    ['/\\evil.com'],
    ['https://x.com/dashboard'],
    ['javascript:alert(1)'],
    ['/login'],
    ['/dashboard\u0000/x'],
    ['dashboard/calendar'],
    [''],
    [undefined],
    [42]
  ])('rechaza %p', (from) => {
    expect(safeReturnPath(from, 'store_admin')).toBeNull()
  })

  it('rechaza una ruta de otro rol, tambien disfrazada con ..', () => {
    expect(safeReturnPath('/control-global', 'professional')).toBeNull()
    expect(safeReturnPath('/dashboard/../control-global', 'store_admin')).toBeNull()
    expect(safeReturnPath('/dashboard/calendar', 'store_admin', true)).toBeNull()
  })

  it('devuelve una ruta interna del area del rol, con su query', () => {
    expect(safeReturnPath('/dashboard/calendar?dia=2026-09-28', 'professional')).toBe(
      '/dashboard/calendar?dia=2026-09-28'
    )
    expect(safeReturnPath('/dashboard', 'admin')).toBe('/dashboard')
    expect(safeReturnPath('/control-global', 'store_admin', true)).toBe('/control-global')
  })

  /**
   * 2026-12-21: la entrada sin destino pasa a la Agenda, pero el contrato del
   * retorno sigue siendo el prefijo `/dashboard` (no `/dashboard/calendar`):
   * el Dashboard explícito y las rutas hermanas vuelven intactas, con su
   * query y su hash.
   */
  it.each([
    ['/dashboard', 'store_admin'],
    ['/dashboard', 'professional'],
    ['/dashboard', 'receptionist'],
    ['/dashboard/calendar', 'store_admin'],
    ['/dashboard/calendar', 'receptionist'],
    ['/dashboard/payments', 'store_admin'],
    ['/dashboard/reports?rango=semana#top', 'store_admin'],
    ['/dashboard/calendar?dia=2026-12-21#turno-3', 'staff'],
    ['/dashboard#resumen', 'admin']
  ])('acepta %s para %s, con query y hash intactos', (from, role) => {
    expect(safeReturnPath(from, role)).toBe(from)
  })

  // La raíz no es un retorno: si lo fuera, el login volvería a `/` y la raíz
  // lo mandaría de nuevo a decidir destino (bucle).
  it.each([
    ['/', 'store_admin', false],
    ['/', 'professional', false],
    ['/', 'receptionist', false],
    ['/', 'client', false],
    ['/', 'store_admin', true],
    ['/?x=1#y', 'store_admin', false]
  ])('rechaza la raíz %p para %s (global: %p)', (from, role, global) => {
    expect(safeReturnPath(from, role, global)).toBeNull()
  })

  it('compara el prefijo por segmento, no por texto', () => {
    expect(safeReturnPath('/dashboardx', 'store_admin')).toBeNull()
    expect(safeReturnPath('/dashboard-calendar', 'receptionist')).toBeNull()
    expect(safeReturnPath('/control-globalx', 'store_admin', true)).toBeNull()
    expect(safeReturnPath('/dashboard/calendar/../../control-global', 'store_admin')).toBeNull()
  })
})
