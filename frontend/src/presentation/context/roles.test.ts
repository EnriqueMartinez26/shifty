import {
  AGENDA_ROUTE,
  canonicalRole,
  getDefaultAppRoute,
  getEntryRoute,
  hasAnyRole,
  ROLES_ADMIN_SUPER
} from './roles'

describe('roles de presentación', () => {
  it.each([
    ['admin', 'store_admin'],
    ['staff', 'professional'],
    ['store_admin', 'store_admin'],
    ['professional', 'professional'],
    ['receptionist', 'receptionist']
  ])('normaliza %s a %s', (role, expected) => {
    expect(canonicalRole(role)).toBe(expected)
  })

  it('el flag global prevalece sobre el rol de tienda para la navegación', () => {
    expect(canonicalRole('client', true)).toBe('super_admin')
    expect(hasAnyRole('client', ROLES_ADMIN_SUPER, true)).toBe(true)
    expect(getDefaultAppRoute('client', true)).toBe('/control-global')
  })

  it('mantiene el destino por defecto de los roles de tienda', () => {
    expect(getDefaultAppRoute('admin')).toBe('/dashboard')
    expect(getDefaultAppRoute('staff')).toBe('/dashboard')
  })

  // El prefijo de `safeReturnPath` sale de `getDefaultAppRoute`: la entrada a
  // la Agenda no lo cambia, o `/dashboard` y sus rutas hermanas dejarían de ser
  // un retorno válido después del login.
  it.each([
    ['store_admin', false, '/dashboard'],
    ['admin', false, '/dashboard'],
    ['professional', false, '/dashboard'],
    ['staff', false, '/dashboard'],
    ['receptionist', false, '/dashboard'],
    ['client', false, '/dashboard'],
    ['', false, '/dashboard'],
    [null, false, '/dashboard'],
    [undefined, false, '/dashboard'],
    ['super_admin', false, '/control-global'],
    ['store_admin', true, '/control-global']
  ])('getDefaultAppRoute(%p, global: %p) sigue siendo %s', (role, global, expected) => {
    expect(getDefaultAppRoute(role, global)).toBe(expected)
  })
})

describe('entrada a la app por rol', () => {
  it('la Agenda vive en /dashboard/calendar', () => {
    expect(AGENDA_ROUTE).toBe('/dashboard/calendar')
  })

  it.each([
    // Roles de tienda con Agenda, también con su nombre heredado.
    ['store_admin', false, '/dashboard/calendar'],
    ['admin', false, '/dashboard/calendar'],
    ['professional', false, '/dashboard/calendar'],
    ['staff', false, '/dashboard/calendar'],
    ['receptionist', false, '/dashboard/calendar'],
    // Superadministración global: por el rol o por la llave global.
    ['super_admin', false, '/control-global'],
    ['super_admin', true, '/control-global'],
    ['store_admin', true, '/control-global'],
    ['client', true, '/control-global'],
    [null, true, '/control-global'],
    // Sin Agenda: el destino de siempre, sin inventar roles ni ampliar acceso.
    ['client', false, '/dashboard'],
    ['desconocido', false, '/dashboard'],
    ['', false, '/dashboard'],
    [null, false, '/dashboard'],
    [undefined, false, '/dashboard'],
    [undefined, undefined, '/dashboard']
  ])('getEntryRoute(%p, global: %p) es %s', (role, global, expected) => {
    expect(getEntryRoute(role, global)).toBe(expected)
  })
})
