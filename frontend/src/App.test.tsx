import { useEffect, type ReactElement, type ReactNode } from 'react'

import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { Outlet } from 'react-router'

import App from './App'
import { afterLoginState } from './presentation/lib/returnPath'

/**
 * Caracterizacion de la tabla de rutas (F12-06): ruta x rol -> que pagina
 * renderiza o adonde redirige. Caja negra: paginas, layouts, sesion y
 * `Sentry.ErrorBoundary` son marcadores; los roles esperados estan escritos a
 * mano aca, no importados de `App`, para que un rol mal transcrito falle.
 */

type Sesion = { token: string | null; user: { role: string; is_global_admin: boolean } | null }

type EstadoAuth = Sesion & {
  isLoading: boolean
  isReconnecting: boolean
  sessionUnavailable: boolean
  signedOut: boolean
  retrySession: () => void
}

let mockAuth: EstadoAuth

// Cada pagina avisa cuando se monta: un montaje fugaz (la pagina se monta y
// enseguida se redirige) no deja marcador, pero si queda aca.
const mockMontajes = jest.fn<void, [string]>()

function mockPage(nombre: string) {
  const Pagina = () => {
    useEffect(() => {
      mockMontajes(nombre)
    }, [])
    return <span data-testid="marker">{`page:${nombre}`}</span>
  }
  return { __esModule: true, default: Pagina }
}

function mockLayout(nombre: string) {
  return {
    __esModule: true,
    default: () => (
      <>
        <span data-testid="marker">{`layout:${nombre}`}</span>
        <Outlet />
      </>
    )
  }
}

function mockAuthProvider({ children }: { children: ReactNode }) {
  return (
    <>
      <span data-testid="marker">auth</span>
      {children}
    </>
  )
}

function mockErrorBoundary({
  children,
  fallback
}: {
  children: ReactNode
  fallback: ReactElement<{ title: string }>
}) {
  return (
    <>
      <span data-testid="marker">{`boundary:${fallback.props.title}`}</span>
      {children}
    </>
  )
}

jest.mock('./infrastructure/observability/sentry', () => ({
  Sentry: { ErrorBoundary: mockErrorBoundary }
}))
jest.mock('./presentation/context/AuthContext', () => ({
  AuthProvider: mockAuthProvider,
  useAuth: () => mockAuth
}))
jest.mock('./presentation/pages/Login', () => mockPage('Login'))
jest.mock('./presentation/pages/ForgotPassword', () => mockPage('ForgotPassword'))
jest.mock('./presentation/pages/ResetPassword', () => mockPage('ResetPassword'))
jest.mock('./presentation/layouts/AdminLayout', () => mockLayout('Admin'))
jest.mock('./presentation/layouts/SuperAdminLayout', () => mockLayout('SuperAdmin'))
jest.mock('./presentation/pages/Dashboard', () => mockPage('Dashboard'))
jest.mock('./presentation/pages/Calendar', () => mockPage('Calendar'))
jest.mock('./presentation/pages/Reports', () => mockPage('Reports'))
jest.mock('./presentation/pages/Payments', () => mockPage('Payments'))
jest.mock('./presentation/pages/Collections', () => mockPage('Collections'))
jest.mock('./presentation/pages/Promotions', () => mockPage('Promotions'))
jest.mock('./presentation/pages/Ledger', () => mockPage('Ledger'))
jest.mock('./presentation/pages/Services', () => mockPage('Services'))
jest.mock('./presentation/pages/Staff', () => mockPage('Staff'))
jest.mock('./presentation/pages/Waitlist', () => mockPage('Waitlist'))
jest.mock('./presentation/pages/PortalBookings', () => mockPage('PortalBookings'))
jest.mock('./presentation/pages/SuperAdmin', () => mockPage('SuperAdmin'))
jest.mock('./presentation/pages/Users', () => mockPage('Users'))
jest.mock('./presentation/pages/PublicBooking', () => mockPage('PublicBooking'))
jest.mock('./presentation/pages/ClientAppointments', () => mockPage('ClientAppointments'))
jest.mock('./presentation/pages/Settings', () => mockPage('Settings'))
jest.mock('./presentation/pages/Legal', () => mockPage('Legal'))
jest.mock('./presentation/pages/Manual', () => mockPage('Manual'))
jest.mock('./presentation/pages/NotFound', () => mockPage('NotFound'))
jest.mock('./presentation/pages/Unsubscribe', () => mockPage('Unsubscribe'))

const SESIONES = {
  super_admin: { public_id: 'usr-super_admin', role: 'super_admin', is_global_admin: true },
  // Un admin de tienda con la llave global cuenta como super admin.
  admin_con_llave_global: {
    public_id: 'usr-admin_con_llave_global',
    role: 'store_admin',
    is_global_admin: true
  },
  store_admin: { public_id: 'usr-store_admin', role: 'store_admin', is_global_admin: false },
  professional: { public_id: 'usr-professional', role: 'professional', is_global_admin: false },
  receptionist: { public_id: 'usr-receptionist', role: 'receptionist', is_global_admin: false },
  client: { public_id: 'usr-client', role: 'client', is_global_admin: false },
  admin_legacy: { public_id: 'usr-admin_legacy', role: 'admin', is_global_admin: false },
  staff_legacy: { public_id: 'usr-staff_legacy', role: 'staff', is_global_admin: false }
} as const

type NombreSesion = keyof typeof SESIONES

const TODOS = Object.keys(SESIONES) as NombreSesion[]
const SUPER: NombreSesion[] = ['super_admin', 'admin_con_llave_global']
const ADMIN_SUPER: NombreSesion[] = [...SUPER, 'store_admin', 'admin_legacy']
const ADMIN_SUPER_PRO: NombreSesion[] = [...ADMIN_SUPER, 'professional', 'staff_legacy']

const BOUNDARY_ADMIN = 'boundary:The admin area is temporarily unavailable'
const BOUNDARY_GLOBAL = 'boundary:Global control is temporarily unavailable'
const BOUNDARY_BOOKING = 'boundary:Booking is temporarily unavailable'

type RutaPanel = {
  ruta: string
  permitidos: NombreSesion[]
  marcadores: string[]
  // Solo `/dashboard/superadmin`: el permitido termina en otra ruta.
  destino?: string
}

const PANEL_ADMIN = ['auth', BOUNDARY_ADMIN, 'layout:Admin']
const PANEL_GLOBAL = ['auth', BOUNDARY_GLOBAL, 'layout:SuperAdmin', 'page:SuperAdmin']

const RUTAS_PANEL: RutaPanel[] = [
  { ruta: '/dashboard', permitidos: TODOS, marcadores: [...PANEL_ADMIN, 'page:Dashboard'] },
  { ruta: '/dashboard/manual', permitidos: TODOS, marcadores: [...PANEL_ADMIN, 'page:Manual'] },
  { ruta: '/dashboard/calendar', permitidos: TODOS, marcadores: [...PANEL_ADMIN, 'page:Calendar'] },
  { ruta: '/dashboard/waitlist', permitidos: TODOS, marcadores: [...PANEL_ADMIN, 'page:Waitlist'] },
  {
    // Limpieza de reservas del portal: solo el dueño o un administrador.
    ruta: '/dashboard/portal-bookings',
    permitidos: ADMIN_SUPER,
    marcadores: [...PANEL_ADMIN, 'page:PortalBookings']
  },
  {
    ruta: '/dashboard/reports',
    permitidos: ADMIN_SUPER_PRO,
    marcadores: [...PANEL_ADMIN, 'page:Reports']
  },
  {
    ruta: '/dashboard/payments',
    // Sin el profesional: el backend le niega la conciliacion, la cola de
    // envios y las devoluciones (FF-21, D-20260930-01).
    permitidos: ADMIN_SUPER,
    marcadores: [...PANEL_ADMIN, 'boundary:Payments are temporarily unavailable', 'page:Payments']
  },
  {
    ruta: '/dashboard/collections',
    permitidos: ADMIN_SUPER_PRO,
    marcadores: [...PANEL_ADMIN, 'page:Collections']
  },
  {
    ruta: '/dashboard/promotions',
    permitidos: ADMIN_SUPER,
    marcadores: [...PANEL_ADMIN, 'page:Promotions']
  },
  {
    ruta: '/dashboard/ledger',
    permitidos: ADMIN_SUPER_PRO,
    marcadores: [...PANEL_ADMIN, 'page:Ledger']
  },
  {
    ruta: '/dashboard/services',
    permitidos: ADMIN_SUPER,
    marcadores: [...PANEL_ADMIN, 'page:Services']
  },
  { ruta: '/dashboard/staff', permitidos: ADMIN_SUPER, marcadores: [...PANEL_ADMIN, 'page:Staff'] },
  { ruta: '/dashboard/users', permitidos: ADMIN_SUPER, marcadores: [...PANEL_ADMIN, 'page:Users'] },
  {
    ruta: '/dashboard/settings',
    permitidos: ADMIN_SUPER,
    marcadores: [...PANEL_ADMIN, 'page:Settings']
  },
  {
    ruta: '/dashboard/superadmin',
    permitidos: SUPER,
    marcadores: PANEL_GLOBAL,
    destino: '/control-global'
  },
  { ruta: '/control-global', permitidos: SUPER, marcadores: PANEL_GLOBAL }
]

// Pantalla de inicio del cliente, que no tiene Agenda.
const INICIO_PANEL = { ruta: '/dashboard', marcadores: [...PANEL_ADMIN, 'page:Dashboard'] }

const CASOS_PANEL = RUTAS_PANEL.flatMap((r) =>
  TODOS.map((sesion) => ({ ...r, sesion, permitido: r.permitidos.includes(sesion) }))
)

// 2026-12-21: la raiz, y la ruta de otro rol a la que vuelve el login, abren
// la Agenda para los roles de tienda (antes '/dashboard'); la
// superadministracion global sigue en /control-global y el cliente, que no
// tiene Agenda, en /dashboard. Con la sesion ya activa, la ruta de otro rol
// sigue llevando a /dashboard (revision de #381, 2026-12-22).
const SIN_AGENDA: NombreSesion[] = ['client']
const TIENDA: NombreSesion[] = TODOS.filter((s) => !SUPER.includes(s) && !SIN_AGENDA.includes(s))
const AGENDA = { ruta: '/dashboard/calendar', marcadores: [...PANEL_ADMIN, 'page:Calendar'] }

const destinoDeInicio = (sesion: NombreSesion) => {
  if (SUPER.includes(sesion)) return { ruta: '/control-global', marcadores: PANEL_GLOBAL }
  if (SIN_AGENDA.includes(sesion)) return INICIO_PANEL
  return AGENDA
}

const CASOS_INICIO = TODOS.map((sesion) => ({ sesion, destino: destinoDeInicio(sesion).ruta }))

const RUTAS_DE_LA_SESION = [
  { ruta: '/login', marcadores: ['auth', 'page:Login'] },
  { ruta: '/forgot-password', marcadores: ['auth', 'page:ForgotPassword'] },
  { ruta: '/reset-password', marcadores: ['auth', 'page:ResetPassword'] }
]

const RUTAS_PUBLICAS = [
  { ruta: '/legal/terminos', marcadores: ['page:Legal'], destino: '/legal/terminos' },
  { ruta: '/legal', marcadores: ['page:Legal'], destino: '/legal/terminos' },
  { ruta: '/booking/mi-tienda', marcadores: [BOUNDARY_BOOKING, 'page:PublicBooking'] },
  { ruta: '/b/mi-tienda', marcadores: [BOUNDARY_BOOKING, 'page:PublicBooking'] },
  { ruta: '/booking/mi-tienda/mis-turnos', marcadores: ['page:ClientAppointments'] },
  { ruta: '/b/mi-tienda/mis-turnos', marcadores: ['page:ClientAppointments'] },
  // Link de baja del mail promocional: publica, sin sesion (2026-10-02).
  { ruta: '/baja', marcadores: ['page:Unsubscribe'] }
]

const sinSesion = (): EstadoAuth => ({
  token: null,
  user: null,
  isLoading: false,
  isReconnecting: false,
  sessionUnavailable: false,
  signedOut: false,
  retrySession: jest.fn()
})

const conSesion = (nombre: NombreSesion): EstadoAuth => ({
  ...sinSesion(),
  token: 'token',
  user: SESIONES[nombre]
})

const marcadores = () => screen.queryAllByTestId('marker').map((el) => el.textContent)

const abrir = (ruta: string) => {
  window.history.pushState({}, '', ruta)
  render(<App />)
}

const esperar = async (pathname: string, esperados: string[]) => {
  await waitFor(() => {
    expect(marcadores()).toEqual(esperados)
    expect(window.location.pathname).toBe(pathname)
  })
}

beforeEach(() => {
  mockAuth = sinSesion()
  mockMontajes.mockClear()
})

afterEach(() => {
  cleanup()
  window.history.pushState({}, '', '/')
})

describe('rutas del panel por rol', () => {
  it.each(CASOS_PANEL)('$ruta con $sesion (permitido: $permitido)', async (caso) => {
    mockAuth = conSesion(caso.sesion)
    abrir(caso.ruta)

    if (caso.permitido) {
      await esperar(caso.destino ?? caso.ruta, caso.marcadores)
    } else {
      await esperar(INICIO_PANEL.ruta, INICIO_PANEL.marcadores)
    }
  })
})

/**
 * 2026-12-22 (revision de #381). Sintoma: recepcion entraba a
 * /dashboard/settings sin sesion, se logueaba y terminaba en /dashboard en vez
 * de la Agenda. Solo la navegacion que hace el login lleva la marca; la misma
 * ruta con la sesion ya activa queda en /dashboard (bloque de arriba).
 */
describe('rutas del panel por rol al volver del login', () => {
  const RECHAZOS = CASOS_PANEL.filter((caso) => !caso.permitido)

  it.each(RECHAZOS)('$ruta con $sesion abre la entrada del rol', async (caso) => {
    mockAuth = conSesion(caso.sesion)
    const marca = afterLoginState(SESIONES[caso.sesion].public_id)
    window.history.pushState({ usr: marca, key: 'login', idx: 0 }, '', caso.ruta)
    render(<App />)

    const inicio = destinoDeInicio(caso.sesion)
    await esperar(inicio.ruta, inicio.marcadores)
    expect(window.history.state?.usr ?? null).toBeNull()
  })

  // Hallazgo de la revision independiente (2026-12-22): la marca queda en el
  // historial; si otra persona inicia sesion en la misma pestaña y vuelve
  // atras a esa entrada, la marca ajena no cambia su destino.
  it.each(RECHAZOS)(
    '$ruta con $sesion y la marca de otro usuario va al inicio del area',
    async (caso) => {
      mockAuth = conSesion(caso.sesion)
      window.history.pushState(
        { usr: afterLoginState('usr-otra-persona'), key: 'atras', idx: 0 },
        '',
        caso.ruta
      )
      render(<App />)

      await esperar(INICIO_PANEL.ruta, INICIO_PANEL.marcadores)
    }
  )
})

describe('rutas del panel sin sesion', () => {
  it.each(RUTAS_PANEL)('$ruta manda a /login y recuerda adonde iba', async ({ ruta }) => {
    abrir(`${ruta}?semana=2`)

    await esperar('/login', ['auth', 'page:Login'])
    expect(window.history.state?.usr).toEqual({ from: `${ruta}?semana=2` })
  })

  it('con la sesion cargandose muestra "Cargando..." y no redirige', () => {
    mockAuth = { ...sinSesion(), isLoading: true }
    abrir('/dashboard/reports')

    expect(screen.getByRole('status')).toHaveTextContent('Cargando...')
    expect(marcadores()).toEqual(['auth'])
    expect(window.location.pathname).toBe('/dashboard/reports')
  })

  it.each(['/dashboard', '/dashboard/reports', '/control-global', '/'])(
    'con la sesión no verificable (%s) ofrece reintentar y no manda a /login',
    async (ruta) => {
      mockAuth = { ...sinSesion(), sessionUnavailable: true }
      abrir(ruta)

      expect(await screen.findByRole('alert')).toHaveTextContent('Tu sesión sigue abierta.')
      expect(marcadores()).toEqual(['auth'])
      expect(window.location.pathname).toBe(ruta)
    }
  )
})

describe('rutas dentro del arbol de sesion, abiertas', () => {
  it.each(RUTAS_DE_LA_SESION)('$ruta sin sesion', async ({ ruta, marcadores: esperados }) => {
    abrir(ruta)

    await esperar(ruta, esperados)
  })

  it.each(RUTAS_DE_LA_SESION)('$ruta con sesion no redirige', async (caso) => {
    mockAuth = conSesion('store_admin')
    abrir(caso.ruta)

    await esperar(caso.ruta, caso.marcadores)
  })
})

const RUTAS_DESCONOCIDAS = [
  '/register',
  '/dashboard/no-existe-2',
  '/cualquier/cosa',
  '/b/mi-tienda/no-existe'
]

describe('raiz y comodin', () => {
  it('sin sesion / va al login sin recordar la ruta', async () => {
    abrir('/')

    await esperar('/login', ['auth', 'page:Login'])
    expect(window.history.state?.usr ?? null).toBeNull()
  })

  it.each(CASOS_INICIO)('con sesion / y $sesion va a $destino', async ({ sesion }) => {
    mockAuth = conSesion(sesion)
    abrir('/')

    const destino = destinoDeInicio(sesion)
    await esperar(destino.ruta, destino.marcadores)
  })

  it('con token y sin usuario cargado va al panel', async () => {
    mockAuth = { ...sinSesion(), token: 'token' }
    abrir('/')

    await esperar('/dashboard', [...PANEL_ADMIN, 'page:Dashboard'])
  })

  // Antes el comodin redirigia al inicio (login o panel): una direccion mal
  // escrita no decia nada y, sin backend, quedaba en "Cargando...".
  it.each(RUTAS_DESCONOCIDAS)(
    'sin sesión %s muestra el 404, sin redirigir ni montar la sesión',
    async (ruta) => {
      abrir(ruta)

      await esperar(ruta, ['page:NotFound'])
    }
  )

  it.each(RUTAS_DESCONOCIDAS)('con sesion %s muestra el 404 sin redirigir', async (ruta) => {
    mockAuth = conSesion('professional')
    abrir(ruta)

    await esperar(ruta, ['page:NotFound'])
  })
})

describe('portal publico: fuera del AuthProvider', () => {
  it.each(RUTAS_PUBLICAS)('$ruta sin sesion', async (caso) => {
    abrir(caso.ruta)

    await esperar(caso.destino ?? caso.ruta, caso.marcadores)
  })

  it.each(RUTAS_PUBLICAS)('$ruta con sesion no la usa ni redirige', async (caso) => {
    mockAuth = conSesion('store_admin')
    abrir(caso.ruta)

    await esperar(caso.destino ?? caso.ruta, caso.marcadores)
  })
})

describe('banner de reconexion', () => {
  it('aparece en el panel', async () => {
    mockAuth = { ...conSesion('store_admin'), isReconnecting: true }
    abrir('/dashboard')

    expect(await screen.findByText('Reconectando...')).toBeInTheDocument()
  })

  it('no existe en el portal publico', async () => {
    mockAuth = { ...conSesion('store_admin'), isReconnecting: true }
    abrir('/booking/mi-tienda')

    await esperar('/booking/mi-tienda', [BOUNDARY_BOOKING, 'page:PublicBooking'])
    expect(screen.queryByText('Reconectando...')).not.toBeInTheDocument()
  })
})

/**
 * 2026-12-21. Entrar por / con sesion de tienda termina en la Agenda por el
 * router y con replace: sin montar el Dashboard en el camino, sin una entrada
 * de historial de mas y esperando a que la sesion se hidrate. Se mira la ruta
 * y que pagina se monta, no el contenido de la Agenda.
 */
describe('entrada a la Agenda', () => {
  it.each(TIENDA)('/ con %s no monta el Dashboard ni agrega historial', async (sesion) => {
    mockAuth = conSesion(sesion)
    window.history.pushState({}, '', '/')
    const entradas = window.history.length
    render(<App />)

    await esperar(AGENDA.ruta, AGENDA.marcadores)
    expect(mockMontajes).toHaveBeenCalledWith('Calendar')
    expect(mockMontajes).not.toHaveBeenCalledWith('Dashboard')
    expect(window.history.length).toBe(entradas)
  })

  it.each(TODOS)('/dashboard explicito con %s abre el Dashboard, no la Agenda', async (sesion) => {
    mockAuth = conSesion(sesion)
    abrir('/dashboard')

    await esperar(INICIO_PANEL.ruta, INICIO_PANEL.marcadores)
    expect(mockMontajes).not.toHaveBeenCalledWith('Calendar')
  })

  it.each(TIENDA)('/dashboard/calendar directo con %s queda en la Agenda', async (sesion) => {
    mockAuth = conSesion(sesion)
    abrir('/dashboard/calendar?dia=2026-12-21#turno')

    await esperar(AGENDA.ruta, AGENDA.marcadores)
    expect(window.location.search).toBe('?dia=2026-12-21')
    expect(window.location.hash).toBe('#turno')
    expect(mockMontajes).not.toHaveBeenCalledWith('Dashboard')
  })

  it('con la sesion hidratandose lentamente espera en / y despues abre la Agenda', async () => {
    mockAuth = { ...sinSesion(), isLoading: true }
    window.history.pushState({}, '', '/')
    const { rerender } = render(<App />)

    expect(await screen.findByRole('status')).toHaveTextContent('Cargando...')
    expect(marcadores()).toEqual(['auth'])
    expect(window.location.pathname).toBe('/')

    mockAuth = conSesion('store_admin')
    rerender(<App />)

    await esperar(AGENDA.ruta, AGENDA.marcadores)
    expect(mockMontajes).not.toHaveBeenCalledWith('Dashboard')
  })

  it('con la sesion vencida / va al login sin destino y sin montar paginas del panel', async () => {
    mockAuth = { ...sinSesion(), isLoading: true }
    window.history.pushState({}, '', '/')
    const { rerender } = render(<App />)
    expect(await screen.findByRole('status')).toHaveTextContent('Cargando...')

    mockAuth = sinSesion()
    rerender(<App />)

    await esperar('/login', ['auth', 'page:Login'])
    expect(window.history.state?.usr ?? null).toBeNull()
    expect(mockMontajes.mock.calls).toEqual([['Login']])
  })

  // 2026-12-22 (revision de #381): el `from` de quien cerro sesion llevaba a la
  // proxima cuenta de la misma pestana a su pagina en vez de a la Agenda.
  it('cerrar sesion en una ruta del panel manda a /login sin destino', async () => {
    mockAuth = conSesion('store_admin')
    window.history.pushState({}, '', '/dashboard/reports?rango=semana#top')
    const { rerender } = render(<App />)
    await esperar('/dashboard/reports', [...PANEL_ADMIN, 'page:Reports'])

    mockAuth = { ...sinSesion(), signedOut: true }
    rerender(<App />)

    await esperar('/login', ['auth', 'page:Login'])
    expect(window.history.state?.usr ?? null).toBeNull()
  })

  it('un enlace profundo sin sesion recuerda la ruta con query y hash', async () => {
    abrir('/dashboard/reports?rango=semana#top')

    await esperar('/login', ['auth', 'page:Login'])
    expect(window.history.state?.usr).toEqual({ from: '/dashboard/reports?rango=semana#top' })
  })
})
