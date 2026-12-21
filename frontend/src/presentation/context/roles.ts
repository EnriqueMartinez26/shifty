export const ROLE_SUPER_ADMIN = 'super_admin'
export const ROLE_STORE_ADMIN = 'store_admin'
export const ROLE_PROFESSIONAL = 'professional'
export const ROLE_RECEPTIONIST = 'receptionist'
// No hay `ROLE_CLIENT`: `canonicalRole` devuelve el rol crudo cuando no es uno
// de los de arriba, asi que el cliente nunca necesito su constante y nadie la
// importaba (2026-09-21).

// Conjuntos con nombre para las guardas de ruta (F12-06): el nombre dice quien
// entra, no como esta escrito el array.
export const ROLES_ADMIN_SUPER = [ROLE_STORE_ADMIN, ROLE_SUPER_ADMIN] as const
export const ROLES_ADMIN_SUPER_PRO = [
  ROLE_STORE_ADMIN,
  ROLE_SUPER_ADMIN,
  ROLE_PROFESSIONAL
] as const
export const ROLES_SUPER = [ROLE_SUPER_ADMIN] as const
// Roles a los que se ofrece el panel de tienda. La lista de cada ruta puede
// ser más acotada; este grupo solo describe Dashboard, Agenda, Lista de espera
// y Manual, cuyo menú incluye a recepción.
export const ROLES_TENANT_STAFF = [
  ROLE_STORE_ADMIN,
  ROLE_SUPER_ADMIN,
  ROLE_PROFESSIONAL,
  ROLE_RECEPTIONIST
] as const

const LEGACY_ROLE_ADMIN = 'admin'
const LEGACY_ROLE_STAFF = 'staff'

export const canonicalRole = (role: string | null | undefined, isGlobalAdmin?: boolean): string => {
  if (isGlobalAdmin) return ROLE_SUPER_ADMIN
  if (!role) return ''
  if (role === LEGACY_ROLE_ADMIN) return ROLE_STORE_ADMIN
  if (role === LEGACY_ROLE_STAFF) return ROLE_PROFESSIONAL
  return role
}

export const hasAnyRole = (
  role: string | null | undefined,
  allowedRoles: readonly string[],
  isGlobalAdmin?: boolean
): boolean => {
  const currentRole = canonicalRole(role, isGlobalAdmin)
  return allowedRoles.includes(currentRole)
}

export const getDefaultAppRoute = (
  role: string | null | undefined,
  isGlobalAdmin?: boolean
): string => {
  const currentRole = canonicalRole(role, isGlobalAdmin)
  return currentRole === ROLE_SUPER_ADMIN ? '/control-global' : '/dashboard'
}

export const AGENDA_ROUTE = '/dashboard/calendar'

// Destino de entrada de `/` y del login sin un retorno valido: la Agenda para
// el personal de la tienda. No es un prefijo: `safeReturnPath` sigue usando
// `getDefaultAppRoute`, o `/dashboard` y sus rutas hermanas dejarian de valer.
export const getEntryRoute = (role: string | null | undefined, isGlobalAdmin?: boolean): string => {
  const currentRole = canonicalRole(role, isGlobalAdmin)
  if (currentRole === ROLE_SUPER_ADMIN) return '/control-global'
  if (hasAnyRole(currentRole, ROLES_TENANT_STAFF)) return AGENDA_ROUTE
  return getDefaultAppRoute(role, isGlobalAdmin)
}
