import { expect, test, type Page, type Response } from '@playwright/test'

/**
 * 2026-12-21. Entrada a la app: `/` con sesión de tienda termina en la Agenda
 * (`/dashboard/calendar`) por el router y con replace; sin sesión pasa por el
 * login y después abre la Agenda; la superadministración global sigue en
 * `/control-global`; `/dashboard` explícito y los enlaces profundos (con query
 * y hash) se respetan. Se prueban URLs e historial, nunca textos ni estructura
 * de la Agenda, que se rediseña por separado.
 */

interface Cuenta {
  email: string
  password: string
}

interface IsolatedFixture {
  kind: 'shifty-isolated-e2e-v1'
  runId: string
  storeSlug: string
  accounts?: { superadmin?: Cuenta; storeAdmin?: Cuenta; receptionist?: Cuenta }
}

const fixtureJson = process.env.E2E_FIXTURE_JSON
if (process.env.E2E_ISOLATED !== '1' || !fixtureJson) {
  throw new Error('E2E requiere el fixture generado por npm run e2e:isolated')
}

const fixture = JSON.parse(fixtureJson) as IsolatedFixture
const runId = process.env.E2E_ISOLATED_RUN_ID
if (
  fixture.kind !== 'shifty-isolated-e2e-v1' ||
  !runId ||
  fixture.runId !== runId ||
  fixture.storeSlug !== `qa-e2e-${runId}`
) {
  throw new Error('El fixture no pertenece a esta corrida aislada')
}

const cuentaSintetica = (cuenta: Cuenta | undefined, rol: string): Cuenta => {
  if (
    !cuenta ||
    typeof cuenta.email !== 'string' ||
    !cuenta.email.endsWith('@example.com') ||
    typeof cuenta.password !== 'string' ||
    cuenta.password.length === 0
  ) {
    throw new Error(`El fixture no trae la cuenta sintética de ${rol}`)
  }
  return cuenta
}

const superadmin = cuentaSintetica(fixture.accounts?.superadmin, 'superadministración')
const storeAdmin = cuentaSintetica(fixture.accounts?.storeAdmin, 'administración de tienda')
const receptionist = cuentaSintetica(fixture.accounts?.receptionist, 'recepción')

const baseUrl = process.env.E2E_BASE_URL
const apiUrl = process.env.E2E_API_URL
if (baseUrl !== 'http://127.0.0.1:13000' || apiUrl !== 'http://127.0.0.1:13000/api') {
  throw new Error('E2E solo admite las URLs loopback del stack descartable')
}

const AGENDA = '/dashboard/calendar'
const DASHBOARD = '/dashboard'

const absoluta = (ruta: string) => new URL(ruta, baseUrl).href
const rutaDe = (url: string) => new URL(url).pathname

/**
 * Cupo del rate limit de /auth/ (RATE_LIMIT_AUTH_PER_MINUTE = 12 por IP,
 * docker-compose.yml; cubetas fijas de 60 s alineadas a UTC en el servidor,
 * core/rate_limit.py). Cada carga de una página con sesión hace un
 * POST /auth/refresh y cada login un POST /auth/login, todos desde la misma IP
 * de loopback. Antes de cada carga o login se reserva una llamada en la cubeta
 * del servidor; si no entra, se espera la siguiente. Con `workers: 1`
 * (playwright.config.ts) nadie más gasta ese cupo mientras corre este archivo.
 */
const LIMITE_AUTH = 12
const CUPO_UTIL = LIMITE_AUTH - 1
const MINUTO_MS = 60_000
// Una acción que arranca más tarde puede caer en la cubeta siguiente.
const ULTIMO_INICIO_SEGURO_MS = 45_000
const MARGEN_CUBETA_MS = 1_500

let desfaseServidorMs: number | undefined
// Al arrancar no se sabe cuánto gastaron el fixture o el proyecto anterior:
// se da la cubeta vigente por llena.
let cubeta: { numero: number; usados: number } | undefined

const horaDelServidor = async (page: Page): Promise<number> => {
  if (desfaseServidorMs === undefined) {
    const antes = Date.now()
    const respuesta = await page.request.get(`${apiUrl}/ops/health/ready`)
    const despues = Date.now()
    const fecha = respuesta.headers()['date']
    const servidor = fecha ? Date.parse(fecha) : Number.NaN
    if (!Number.isFinite(servidor)) {
      throw new Error('El stack aislado no informó su hora (cabecera Date)')
    }
    // `Date` trunca al segundo: el punto medio de ese segundo.
    desfaseServidorMs = servidor + 500 - (antes + despues) / 2
  }
  return Date.now() + desfaseServidorMs
}

const reservarCupoAuth = async (page: Page) => {
  let ahora = await horaDelServidor(page)
  let numero = Math.floor(ahora / MINUTO_MS)
  if (!cubeta) cubeta = { numero, usados: CUPO_UTIL }
  if (cubeta.numero !== numero) cubeta = { numero, usados: 0 }
  if (cubeta.usados + 1 > CUPO_UTIL || ahora - numero * MINUTO_MS > ULTIMO_INICIO_SEGURO_MS) {
    await page.waitForTimeout((numero + 1) * MINUTO_MS - ahora + MARGEN_CUBETA_MS)
    ahora = await horaDelServidor(page)
    numero = Math.floor(ahora / MINUTO_MS)
    cubeta = { numero, usados: 0 }
  }
  cubeta.usados += 1
}

/** `/me` responde cuando la sesión terminó de hidratarse. */
const esperarSesion = (page: Page): Promise<Response> =>
  page.waitForResponse((respuesta) => rutaDe(respuesta.url()) === '/api/me')

const ir = async (page: Page, ruta: string) => {
  await reservarCupoAuth(page)
  await page.goto(ruta)
}

const recargar = async (page: Page) => {
  await reservarCupoAuth(page)
  await page.reload()
}

const atras = async (page: Page) => {
  await reservarCupoAuth(page)
  await page.goBack()
}

const adelante = async (page: Page) => {
  await reservarCupoAuth(page)
  await page.goForward()
}

const iniciarSesion = async (page: Page, cuenta: Cuenta) => {
  await expect(page).toHaveURL(absoluta('/login'))
  await page.getByLabel('Email', { exact: true }).fill(cuenta.email)
  await page.getByLabel('Contraseña', { exact: true }).fill(cuenta.password)
  await reservarCupoAuth(page)
  const login = page.waitForResponse((respuesta) => rutaDe(respuesta.url()) === '/api/auth/login')
  await page.getByRole('button', { name: /Entrar al Panel/ }).click()
  expect((await login).ok(), 'el login del stack aislado falló').toBe(true)
}

/** La URL llega a `ruta` y no se mueve (sin bucles ni redirecciones tardías). */
const quedaEn = async (page: Page, ruta: string) => {
  await expect(page).toHaveURL(absoluta(ruta))
  await page.waitForTimeout(1_000)
  expect(page.url()).toBe(absoluta(ruta))
}

/** Rutas por las que pasa el marco principal, también las del router (replace/push). */
const registrarNavegaciones = (page: Page): string[] => {
  const rutas: string[] = []
  page.on('framenavigated', (frame) => {
    if (frame === page.mainFrame()) rutas.push(rutaDe(frame.url()))
  })
  return rutas
}

const largoDelHistorial = (page: Page) => page.evaluate(() => globalThis.history.length)

// Sin traza: guardaría lo tipeado en el login y el cuerpo de /auth/login, y CI
// sube test-results como artefacto aunque las cuentas sean sintéticas.
test.use({ trace: 'off' })

test.describe('entrada a la Agenda', () => {
  // Esperar una cubeta nueva del rate limit puede llevar hasta un minuto.
  test.describe.configure({ timeout: 180_000 })

  test('/ sin sesión: login y después la Agenda, estable al recargar', async ({ page }) => {
    const rutas = registrarNavegaciones(page)
    await ir(page, '/')
    await expect(page).toHaveURL(absoluta('/login'))

    await iniciarSesion(page, storeAdmin)

    await expect(page).toHaveURL(absoluta(AGENDA))
    expect(rutas, 'el login no pasa por el Dashboard').not.toContain(DASHBOARD)

    const sesion = esperarSesion(page)
    await recargar(page)
    await sesion
    await quedaEn(page, AGENDA)
  })

  test('/ con sesión restaurada abre la Agenda directo; atrás y adelante sin bucles', async ({
    page
  }) => {
    // La sesión se arma volviendo a la Agenda desde el login, para no depender
    // del destino por defecto.
    await ir(page, AGENDA)
    await iniciarSesion(page, storeAdmin)
    await expect(page).toHaveURL(absoluta(AGENDA))

    const rutas = registrarNavegaciones(page)
    const entradas = await largoDelHistorial(page)
    const sesion = esperarSesion(page)
    await ir(page, '/')
    await sesion
    await quedaEn(page, AGENDA)

    // Al arrancar, el router hace un replaceState sobre la misma URL y el marco
    // lo informa como otra navegación a `/`: se colapsan las repetidas.
    const camino = rutas.filter((ruta, i) => i === 0 || ruta !== rutas[i - 1])
    expect(camino, `la raíz va directo a la Agenda (${rutas.join(' -> ')})`).toEqual(['/', AGENDA])
    // Replace: la raíz no queda en el historial (si quedara, atrás volvería a
    // la raíz y la raíz de nuevo a la Agenda).
    expect(await largoDelHistorial(page)).toBe(entradas + 1)

    await atras(page)
    await quedaEn(page, AGENDA)
    await adelante(page)
    await quedaEn(page, AGENDA)
    expect(await largoDelHistorial(page)).toBe(entradas + 1)
  })

  test('/dashboard explícito abre el Dashboard al volver del login y al recargar', async ({
    page
  }) => {
    await ir(page, DASHBOARD)
    await iniciarSesion(page, storeAdmin)
    await quedaEn(page, DASHBOARD)

    const sesion = esperarSesion(page)
    await recargar(page)
    await sesion
    await quedaEn(page, DASHBOARD)
  })

  test('un enlace profundo con query y hash vuelve íntegro después del login', async ({ page }) => {
    const destino = '/dashboard/reports?rango=semana#top'
    await ir(page, destino)
    await iniciarSesion(page, storeAdmin)

    await quedaEn(page, destino)
  })

  test('una ruta de otro rol cae en la Agenda al volver del login y en el Dashboard con la sesión activa', async ({
    page
  }) => {
    await ir(page, '/control-global')
    await iniciarSesion(page, storeAdmin)

    await quedaEn(page, AGENDA)

    // Con la sesión ya activa la guarda conserva su destino de siempre.
    const sesion = esperarSesion(page)
    await ir(page, '/control-global')
    await sesion
    await quedaEn(page, DASHBOARD)
  })

  test('superadministración global: / va a /control-global', async ({ page }) => {
    const rutas = registrarNavegaciones(page)
    await ir(page, '/')
    await iniciarSesion(page, superadmin)

    await quedaEn(page, '/control-global')
    expect(rutas).not.toContain(AGENDA)

    const sesion = esperarSesion(page)
    await recargar(page)
    await sesion
    await quedaEn(page, '/control-global')
  })

  test('recepción: / va a la Agenda después del login', async ({ page }) => {
    const rutas = registrarNavegaciones(page)
    await ir(page, '/')
    await iniciarSesion(page, receptionist)

    await quedaEn(page, AGENDA)
    expect(rutas).not.toContain(DASHBOARD)
  })

  // Configuración es solo de administradores (revisión de #381, 2026-12-22).
  test('recepción: /dashboard/settings vuelve del login a la Agenda y con sesión va al Dashboard', async ({
    page
  }) => {
    const rutas = registrarNavegaciones(page)
    await ir(page, '/dashboard/settings')
    await iniciarSesion(page, receptionist)

    await quedaEn(page, AGENDA)
    expect(rutas, 'el retorno del login no pasa por el Dashboard').not.toContain(DASHBOARD)

    const sesion = esperarSesion(page)
    await ir(page, '/dashboard/settings')
    await sesion
    await quedaEn(page, DASHBOARD)
  })

  test('el portal público y los legales no entran a la sesión', async ({ page }) => {
    const llamadasAuth: string[] = []
    page.on('request', (pedido) => {
      if (rutaDe(pedido.url()).startsWith('/api/auth/')) llamadasAuth.push(pedido.url())
    })

    await page.goto('/legal/terminos')
    await quedaEn(page, '/legal/terminos')
    await page.goto(`/b/${fixture.storeSlug}`)
    // La reserva puede sumar su propia query: se mira la ruta.
    await expect.poll(() => rutaDe(page.url())).toBe(`/b/${fixture.storeSlug}`)
    await page.waitForTimeout(1_000)
    expect(rutaDe(page.url())).toBe(`/b/${fixture.storeSlug}`)

    expect(llamadasAuth).toEqual([])
  })
})
