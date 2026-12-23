import type { APIRequestContext, Page } from '@playwright/test'

/**
 * Cupo del rate limit de /auth/ (RATE_LIMIT_AUTH_PER_MINUTE = 12 por IP,
 * docker-compose.yml; cubetas fijas de 60 s alineadas a UTC en el servidor,
 * core/rate_limit.py). Cada carga de una página con sesión hace un
 * POST /auth/refresh y cada login un POST /auth/login, todos desde la misma IP
 * de loopback. Antes de cada carga o login se reserva una llamada en la cubeta
 * del servidor; si no entra, se espera la siguiente.
 *
 * El estado vive en este módulo para que TODOS los specs que tocan /auth/
 * compartan un solo presupuesto: con `workers: 1` (playwright.config.ts) los
 * archivos de un proyecto corren en el mismo proceso y comparten el módulo.
 * Un proceso nuevo (otro proyecto, o el worker que Playwright levanta después
 * de un fallo o para un reintento) arranca sin saber cuánto se gastó y da la
 * cubeta vigente por llena: un reintento nunca gasta dos veces el mismo cupo.
 */
const LIMITE_AUTH = 12
const CUPO_UTIL = LIMITE_AUTH - 1
const MINUTO_MS = 60_000
// Una acción que arranca más tarde puede caer en la cubeta siguiente.
const ULTIMO_INICIO_SEGURO_MS = 45_000
const MARGEN_CUBETA_MS = 1_500

let desfaseServidorMs: number | undefined
// Al arrancar no se sabe cuánto gastaron el fixture o el proceso anterior:
// se da la cubeta vigente por llena.
let cubeta: { numero: number; usados: number } | undefined

type ConPedidos = Page | APIRequestContext

const contextoDePedidos = (origen: ConPedidos): APIRequestContext =>
  'request' in origen ? origen.request : origen

const esperar = (ms: number) => new Promise<void>((resolver) => globalThis.setTimeout(resolver, ms))

const apiUrl = () => {
  const url = process.env.E2E_API_URL
  if (url !== 'http://127.0.0.1:13000/api') {
    throw new Error('E2E solo admite las URLs loopback del stack descartable')
  }
  return url
}

const horaDelServidor = async (origen: ConPedidos): Promise<number> => {
  if (desfaseServidorMs === undefined) {
    const antes = Date.now()
    // /ops/ no cae en la política de /auth/: medir la hora no gasta cupo.
    const respuesta = await contextoDePedidos(origen).get(`${apiUrl()}/ops/health/ready`)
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

/** Reserva una llamada a /auth/ en la cubeta del servidor, o espera la próxima. */
export const reservarCupoAuth = async (origen: ConPedidos): Promise<void> => {
  let ahora = await horaDelServidor(origen)
  let numero = Math.floor(ahora / MINUTO_MS)
  if (!cubeta) cubeta = { numero, usados: CUPO_UTIL }
  if (cubeta.numero !== numero) cubeta = { numero, usados: 0 }
  if (cubeta.usados + 1 > CUPO_UTIL || ahora - numero * MINUTO_MS > ULTIMO_INICIO_SEGURO_MS) {
    await esperar((numero + 1) * MINUTO_MS - ahora + MARGEN_CUBETA_MS)
    ahora = await horaDelServidor(origen)
    numero = Math.floor(ahora / MINUTO_MS)
    cubeta = { numero, usados: 0 }
  }
  cubeta.usados += 1
}

/** Esperar una cubeta nueva puede llevar hasta un minuto por llamada. */
export const TIMEOUT_CON_CUPO_AUTH_MS = 180_000
