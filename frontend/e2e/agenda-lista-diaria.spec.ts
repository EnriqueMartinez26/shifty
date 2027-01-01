import {
  expect,
  test,
  type APIRequestContext,
  type Locator,
  type Page,
  type TestInfo
} from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { mkdir, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'

import { ANCHOS_DE_LA_BARRA, comprobarBarraDeLaAgenda } from './support/agendaToolbar'
import { reservarCupoAuth } from './support/authBudget'

// Sin traza: guardaría lo tipeado en el login y el cuerpo de /auth/login, y CI
// sube test-results como artefacto aunque las cuentas sean sintéticas.
test.use({ trace: 'off' })

interface StoreAdminAccount {
  email: string
  password: string
}

interface IsolatedFixture {
  kind: 'shifty-isolated-e2e-v1'
  runId: string
  storeSlug: string
  accounts?: { storeAdmin?: StoreAdminAccount }
  services: Array<{ id: string; name: string; durationMinutes: number; price: number }>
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
  fixture.storeSlug !== `qa-e2e-${runId}` ||
  fixture.services.length !== 2
) {
  throw new Error('El fixture no pertenece a esta corrida aislada')
}

// La cuenta sale de `fixture.accounts` (#381): sin ella el spec no corre.
const cuentaSintetica = (cuenta: StoreAdminAccount | undefined): StoreAdminAccount => {
  if (
    !cuenta ||
    typeof cuenta.email !== 'string' ||
    !cuenta.email.endsWith('@example.com') ||
    typeof cuenta.password !== 'string' ||
    cuenta.password.length === 0
  ) {
    throw new Error('El fixture no trae la cuenta sintética de administración de tienda')
  }
  return cuenta
}
const storeAdmin = cuentaSintetica(fixture.accounts?.storeAdmin)

const baseUrl = process.env.E2E_BASE_URL
const apiUrl = process.env.E2E_API_URL
if (baseUrl !== 'http://127.0.0.1:13000' || apiUrl !== 'http://127.0.0.1:13000/api') {
  throw new Error('E2E solo admite las URLs loopback del stack descartable')
}

const AGENDA = '/dashboard/calendar'
const COBROS = '/dashboard/collections'
const EN_LA_AGENDA = new RegExp(`${AGENDA}$`)

const rutaDe = (url: string) => new URL(url).pathname

/**
 * Nombre sintético único por test e intento: un reintento no choca con lo que
 * dejó el intento anterior (modo estricto de los localizadores) y ningún test
 * depende del orden de los demás.
 */
const etiqueta = (testInfo: TestInfo, base: string) =>
  `${base} ${runId.slice(-6)}${testInfo.retry > 0 ? ` r${testInfo.retry}` : ''}`

/** Contacto sintético por turno: el tope de reservas futuras es por teléfono. */
const telefonoSintetico = () =>
  `+549115${String(Math.floor(Math.random() * 10_000_000)).padStart(7, '0')}`

const sumarDias = (dateKey: string, dias: number) => {
  const [year, month, day] = dateKey.split('-').map(Number)
  return new Date(Date.UTC(year!, month! - 1, day! + dias)).toISOString().slice(0, 10)
}

const instanteArgentino = (dateKey: string, hora: string) =>
  new Date(`${dateKey}T${hora}:00-03:00`).toISOString()

// --- Sesión y navegación: cada carga con sesión y cada login gastan /auth/ ---

const ir = async (page: Page, ruta: string) => {
  await reservarCupoAuth(page)
  await page.goto(ruta)
}

/**
 * Entra por la Agenda y vuelve a ella después del login (#381). El token de
 * acceso se toma de la respuesta del login de la UI y vive solo en la memoria
 * del test: no hay un segundo POST /auth/login por API.
 */
const iniciarSesionEnLaAgenda = async (page: Page): Promise<string> => {
  await ir(page, AGENDA)
  await expect(page).toHaveURL(/\/login(?:\?|$)/)
  await page.getByLabel('Email', { exact: true }).fill(storeAdmin.email)
  await page.getByLabel('Contraseña', { exact: true }).fill(storeAdmin.password)
  await reservarCupoAuth(page)
  const login = page.waitForResponse((respuesta) => rutaDe(respuesta.url()) === '/api/auth/login')
  await page.getByRole('button', { name: /Entrar al Panel/ }).click()
  const respuesta = await login
  expect(respuesta.ok(), 'el login del stack aislado falló').toBe(true)
  const cuerpo = (await respuesta.json()) as { data?: { access_token?: unknown } }
  const token = cuerpo.data?.access_token
  if (typeof token !== 'string' || token.length === 0) {
    throw new Error('El login del stack aislado no devolvió un token de acceso')
  }
  await expect(page).toHaveURL(EN_LA_AGENDA)
  await expect(page.getByRole('heading', { name: 'Agenda', exact: true })).toBeVisible()
  return token
}

const fechaDeHoy = async (page: Page) => {
  const todayButton = page.getByRole('button', { name: 'Hoy', exact: true })
  if (await todayButton.count()) {
    await expect(todayButton).toHaveAttribute('aria-pressed', 'true')
  } else {
    await expect(page.getByRole('group', { name: 'Navegación de fecha' })).toContainText('Hoy,')
  }
  return page.getByLabel('Otra fecha').inputValue()
}

const abrirFecha = async (page: Page, dateKey: string) => {
  await page.getByLabel('Otra fecha').fill(dateKey)
  await expect(page.getByLabel('Otra fecha')).toHaveValue(dateKey)
}

const listaDelDia = (page: Page) => page.locator('section[aria-labelledby="agenda-daily-heading"]')

const tarjeta = (scope: Page | Locator, nombre: string) =>
  scope.locator('article').filter({ hasText: nombre })

/** Rotulo de estado de la tarjeta (#386: texto visible con un icono propio). */
const estadoDe = (card: Locator) => card.getByTestId('agenda-event-status')

// --- Datos sintéticos por API (no tocan /auth/) ---

interface Recurso {
  public_id: string
  status?: string
}

interface Api {
  post: (ruta: string, data: unknown) => Promise<Recurso>
  patch: (ruta: string, data: unknown) => Promise<Recurso>
}

const apiDelPanel = (request: APIRequestContext, token: string): Api => {
  const headers = { authorization: `Bearer ${token}`, 'content-type': 'application/json' }
  const enviar = (metodo: 'post' | 'patch') => async (ruta: string, data: unknown) => {
    const respuesta = await request[metodo](`${apiUrl}${ruta}`, { headers, data })
    expect(respuesta.ok(), `${metodo.toUpperCase()} ${ruta}: HTTP ${respuesta.status()}`).toBe(true)
    return ((await respuesta.json()) as { data: Recurso }).data
  }
  return { post: enviar('post'), patch: enviar('patch') }
}

interface AgendaPropia {
  serviceId: string
  staffId: string
}

/** Servicio y recurso propios del intento: ningún otro test usa sus horarios. */
const prepararAgendaPropia = async (
  api: Api,
  nombre: string,
  { conSena }: { conSena: boolean }
): Promise<AgendaPropia> => {
  if (conSena) {
    // La seña obligatoria exige un canal: el WhatsApp sintético de la tienda.
    await api.patch('/stores/me', { whatsapp_number: '11 5555 0303' })
  }
  const servicio = await api.post('/services/', {
    name: `Servicio ${nombre}`,
    duration_minutes: 30,
    price: 1111,
    ...(conSena
      ? { deposit_mode: 'required', deposit_type: 'percent', deposit_amount: 30 }
      : { deposit_mode: 'none', deposit_type: 'percent', deposit_amount: null })
  })
  const recurso = await api.post('/staff/', {
    kind: 'resource',
    display_name: `Recurso ${nombre}`,
    service_ids: [servicio.public_id]
  })
  for (let day = 0; day <= 6; day += 1) {
    await api.post(`/staff/${recurso.public_id}/schedules`, {
      day_of_week: day,
      start_time: '09:00:00',
      end_time: '18:00:00'
    })
  }
  return { serviceId: servicio.public_id, staffId: recurso.public_id }
}

interface TurnoSintetico {
  dateKey: string
  hora: string
  cliente: string
}

/** Alta del panel para un cliente: nace confirmada (también en el pasado). */
const turnoDelPanel = (
  api: Api,
  agenda: AgendaPropia,
  { dateKey, hora, cliente }: TurnoSintetico
) =>
  api.post('/appointments/', {
    service_id: agenda.serviceId,
    staff_id: agenda.staffId,
    starts_at: instanteArgentino(dateKey, hora),
    client_name: cliente,
    client_phone: telefonoSintetico(),
    idempotency_key: `agenda-panel-${randomUUID()}`
  })

/** Reserva pública con seña obligatoria por WhatsApp: nace `pending_payment`. */
const reservaConSena = async (
  request: APIRequestContext,
  agenda: AgendaPropia,
  { dateKey, hora, cliente }: TurnoSintetico
) => {
  const respuesta = await request.post(`${apiUrl}/public/appointments`, {
    data: {
      service_id: agenda.serviceId,
      staff_id: agenda.staffId,
      starts_at: instanteArgentino(dateKey, hora),
      client_name: cliente,
      client_phone: telefonoSintetico(),
      // Un email por reserva: el mismo email con otro teléfono es un 409.
      client_email: `qa-sena-${randomUUID().slice(0, 8)}@example.com`,
      payment_method: 'manual',
      accepts_terms: true,
      // Una clave por intento: un reintento no reproduce la reserva vieja.
      idempotency_key: `agenda-pending-${randomUUID()}`
    }
  })
  expect(respuesta.status(), 'la reserva con seña del stack aislado falló').toBe(201)
  expect(((await respuesta.json()) as { data: { status: string } }).data.status).toBe(
    'pending_payment'
  )
}

// --- Aserciones de presentación ---

const checkNoHorizontalOverflow = async (page: Page, width: number) => {
  const { overflow, offenders } = await page.evaluate(() => {
    const viewportWidth = document.documentElement.clientWidth
    const offenders = [...document.querySelectorAll<HTMLElement>('body *')]
      .map((element) => {
        const rect = element.getBoundingClientRect()
        return {
          tag: element.tagName.toLowerCase(),
          className: typeof element.className === 'string' ? element.className : '',
          right: Math.round(rect.right),
          width: Math.round(rect.width)
        }
      })
      .filter((element) => element.right > viewportWidth + 1)
      .slice(0, 8)

    return { overflow: document.documentElement.scrollWidth - viewportWidth, offenders }
  })
  expect(
    overflow,
    `la Agenda desborda horizontalmente a ${width}px: ${JSON.stringify(offenders)}`
  ).toBeLessThanOrEqual(0)
}

const assertAgendaCardContentFits = async (card: Locator, label: string) => {
  const article = await card.boundingBox()
  if (!article) throw new Error(`No se pudo medir el artículo de ${label}`)

  const items = card.locator(
    '[data-testid="agenda-event-status"], [data-testid="agenda-event-charge-status"], button, a'
  )
  for (let index = 0; index < (await items.count()); index += 1) {
    const item = items.nth(index)
    if (!(await item.isVisible())) continue
    const bounds = await item.boundingBox()
    if (!bounds) throw new Error(`No se pudo medir un control de ${label}`)
    expect(
      bounds.x,
      `${label}: el control sale por la izquierda del artículo`
    ).toBeGreaterThanOrEqual(article.x - 1)
    expect(
      bounds.x + bounds.width,
      `${label}: el control sale por la derecha del artículo`
    ).toBeLessThanOrEqual(article.x + article.width + 1)
    expect(bounds.y, `${label}: el control sale por arriba del artículo`).toBeGreaterThanOrEqual(
      article.y - 1
    )
    expect(
      bounds.y + bounds.height,
      `${label}: el control sale por abajo del artículo`
    ).toBeLessThanOrEqual(article.y + article.height + 1)
  }

  const statusLabels = card.getByTestId('agenda-event-status').locator('span')
  for (let index = 0; index < (await statusLabels.count()); index += 1) {
    const splitWords = await statusLabels.nth(index).evaluate((element) => {
      const split: Array<{ word: string; fragments: number }> = []
      const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT)
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        const text = node.textContent ?? ''
        for (const match of text.matchAll(/\S+/g)) {
          const start = match.index
          if (start === undefined) continue
          const range = document.createRange()
          range.setStart(node, start)
          range.setEnd(node, start + match[0].length)
          const fragments = range.getClientRects().length
          if (fragments !== 1) split.push({ word: match[0], fragments })
        }
      }
      return split
    })
    expect(splitWords, `${label}: no se parten palabras del estado`).toEqual([])
  }

  const statusRow = card.getByTestId('agenda-event-status-row')
  const actionsRow = card.getByTestId('agenda-event-actions')
  if ((await statusRow.count()) > 0 && (await actionsRow.count()) > 0) {
    const statusBounds = await statusRow.boundingBox()
    const actionsBounds = await actionsRow.boundingBox()
    if (!statusBounds || !actionsBounds) throw new Error(`No se pudo medir las filas de ${label}`)
    expect(
      Math.abs(statusBounds.x - actionsBounds.x),
      `${label}: estado y acciones alineados`
    ).toBeLessThanOrEqual(1)
    expect(
      Math.abs(statusBounds.x + statusBounds.width - (actionsBounds.x + actionsBounds.width)),
      `${label}: el estado ocupa el ancho de las acciones`
    ).toBeLessThanOrEqual(1)
  }
}

const assertOrangeButtonsHaveWhiteContent = async (
  page: Page,
  root: Locator = page.locator('body')
) => {
  const orangeButtons = root.locator('button')
  // Each orange button is tagged while it is listed: re-finding it later by
  // position raced with panels that render more buttons above it (2026-12-22,
  // "Guardar bloqueo" listed at nth(12) resolved to "Vacaciones" on hover).
  const buttons = await orangeButtons.evaluateAll((elements) => {
    for (const tagged of document.querySelectorAll('[data-e2e-orange-button]')) {
      tagged.removeAttribute('data-e2e-orange-button')
    }
    return elements.flatMap((element, index) => {
      const button = element as HTMLButtonElement
      const style = globalThis.getComputedStyle(button)
      const rect = button.getBoundingClientRect()
      if (
        rect.width === 0 ||
        rect.height === 0 ||
        style.visibility === 'hidden' ||
        !style.backgroundImage.includes('rgb(255, 140, 66)') ||
        !style.backgroundImage.includes('rgb(230, 126, 34)')
      ) {
        return []
      }
      button.dataset.e2eOrangeButton = String(index)
      return [{ index, label: button.innerText.trim() }]
    })
  })

  expect(buttons.length).toBeGreaterThan(0)
  for (const { index, label } of buttons) {
    const button = root.locator(`button[data-e2e-orange-button="${index}"]`)
    await button.hover()
    await expect(button, label).toHaveCSS('color', 'rgb(255, 255, 255)')
    const hoverIconStrokes = await button
      .locator('svg')
      .evaluateAll((icons) => icons.map((icon) => globalThis.getComputedStyle(icon).stroke))
    expect(
      hoverIconStrokes.every((stroke) => stroke === 'rgb(255, 255, 255)'),
      label
    ).toBe(true)

    await button.focus()
    await expect(button, label).toHaveCSS('color', 'rgb(255, 255, 255)')
    const focusIconStrokes = await button
      .locator('svg')
      .evaluateAll((icons) => icons.map((icon) => globalThis.getComputedStyle(icon).stroke))
    expect(
      focusIconStrokes.every((stroke) => stroke === 'rgb(255, 255, 255)'),
      label
    ).toBe(true)
  }
}

/** Clase del ícono de estado: la forma, no el color. */
const iconoDeEstado = async (card: Locator) =>
  (await estadoDe(card).locator('svg').first().getAttribute('class')) ?? ''

/** Texto visible de la tarjeta sin botones, enlaces ni rótulos solo accesibles. */
const textoVisibleSinControles = (card: Locator) =>
  card.evaluate((element) => {
    const copia = element.cloneNode(true) as HTMLElement
    copia.querySelectorAll('button, a, [role="img"]').forEach((nodo) => nodo.remove())
    return copia.textContent ?? ''
  })

/** El foco está dentro de `scope` (no en `body` ni detrás del diálogo). */
const focoDentroDe = (scope: Locator) =>
  scope.evaluate((element) => element.contains(document.activeElement))

const elementoEnfocado = (page: Page) =>
  page.evaluate(() => {
    const activo = document.activeElement
    if (!activo || activo === document.body) return 'body'
    return activo.getAttribute('aria-label') ?? activo.textContent?.trim() ?? activo.tagName
  })

// Esperar una cubeta nueva del rate limit puede llevar hasta un minuto por
// carga o login; el test que pasa por Cobros hace cuatro.
test.describe.configure({ timeout: 240_000 })

test.describe('Agenda diaria del panel', () => {
  test('abre la ruta directa, mantiene acciones reales y se adapta a móvil y escritorio', async ({
    page,
    request
  }, testInfo) => {
    const token = await iniciarSesionEnLaAgenda(page)
    const dailyView = page.getByRole('button', { name: 'Día', exact: true })
    await expect(dailyView).toHaveAttribute('aria-pressed', 'true')
    const todayDateKey = await fechaDeHoy(page)
    await assertOrangeButtonsHaveWhiteContent(page)
    const datePicker = page.getByLabel('Otra fecha')
    await expect(datePicker).toBeVisible()
    await page.screenshot({
      path: testInfo.outputPath('agenda-hoy-seleccionado.png'),
      fullPage: true
    })

    // Los datos de mañana se crean antes de pedir ese día: la Agenda los trae
    // al abrirlo, sin recargar ni gastar otro /auth/refresh.
    const dateKey = sumarDias(todayDateKey, 1)
    const api = apiDelPanel(request, token)
    const pendingClientName = etiqueta(testInfo, 'QA Seña')
    const agendaConSena = await prepararAgendaPropia(api, pendingClientName, { conSena: true })
    await reservaConSena(request, agendaConSena, {
      dateKey,
      hora: '11:00',
      cliente: pendingClientName
    })

    await page.getByRole('button', { name: 'Siguiente' }).click()
    await expect(datePicker).toHaveValue(dateKey)
    const pendingCard = tarjeta(page, pendingClientName)
    await expect(pendingCard).toBeVisible()
    await expect(estadoDe(pendingCard)).toHaveText('Pendiente de pago')
    await expect(pendingCard).toHaveCSS('background-color', 'rgb(255, 255, 255)')
    await page.screenshot({ path: testInfo.outputPath('agenda-pendiente.png'), fullPage: true })

    for (const width of [320, 390, 1280]) {
      await page.setViewportSize({ width, height: 900 })
      if (width === 1280) {
        await expect(
          page.getByRole('button', { name: 'Agenda del día', exact: true })
        ).toHaveAttribute('aria-pressed', 'true')
      } else {
        await expect(dailyView).toHaveAttribute('aria-pressed', 'true')
      }
      await expect(datePicker).toHaveValue(dateKey)
      await expect(page.getByRole('button', { name: 'Anterior' })).toBeVisible()
      await expect(page.getByRole('button', { name: 'Siguiente' })).toBeVisible()
      await expect(page.getByRole('button', { name: 'Nuevo turno' })).toBeVisible()
      await expect(pendingCard).toBeVisible()
      await expect(pendingCard).toHaveCSS(
        'background-color',
        width === 1280 ? 'rgb(255, 240, 213)' : 'rgb(255, 255, 255)'
      )
      const agendaHeadingBox = await page
        .getByRole('heading', { name: 'Agenda', exact: true })
        .boundingBox()
      const newAppointmentButtonBox = await page
        .getByRole('button', { name: 'Nuevo turno' })
        .boundingBox()
      expect.soft(agendaHeadingBox).not.toBeNull()
      expect.soft(newAppointmentButtonBox).not.toBeNull()
      if (agendaHeadingBox && newAppointmentButtonBox) {
        expect
          .soft(agendaHeadingBox.x + agendaHeadingBox.width)
          .toBeLessThanOrEqual(newAppointmentButtonBox.x)
      }
      const todayButton = page.getByRole('button', { name: 'Hoy', exact: true })
      await expect.soft(todayButton).toBeVisible()
      await checkNoHorizontalOverflow(page, width)
      await page.screenshot({
        path: testInfo.outputPath(`agenda-${width}-px.png`),
        fullPage: true,
        scale: 'css'
      })
      if (await todayButton.isVisible()) {
        await todayButton.click()
        await expect(datePicker).toHaveValue(todayDateKey)
        await page.getByRole('button', { name: 'Siguiente' }).click()
        await expect(datePicker).toHaveValue(dateKey)
      }
    }

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.getByRole('button', { name: 'Hoy' }).click()
    await expect(page.getByRole('button', { name: 'Hoy' })).toHaveAttribute('aria-pressed', 'true')
    await assertOrangeButtonsHaveWhiteContent(page)
    await page.getByRole('button', { name: 'Mañana' }).click()
    await page.setViewportSize({ width: 412, height: 900 })
    await abrirFecha(page, dateKey)

    await page.getByRole('button', { name: 'Nuevo turno' }).click()
    const appointmentForm = page.locator('form').last()
    await appointmentForm
      .getByRole('combobox', { name: 'Servicio', exact: true })
      .selectOption(fixture.services[0]!.id)
    await appointmentForm.getByLabel('Fecha', { exact: true }).fill(dateKey)
    // El recurso del fixture es compartido: un reintento usa otra hora.
    await appointmentForm
      .getByLabel('Hora', { exact: true })
      .fill(`${String(13 + testInfo.retry).padStart(2, '0')}:00`)
    const clientName = etiqueta(testInfo, 'QA Agenda')
    await appointmentForm.getByLabel('Nombre del cliente', { exact: true }).fill(clientName)
    await appointmentForm.getByLabel('Teléfono', { exact: true }).fill(telefonoSintetico())
    await assertOrangeButtonsHaveWhiteContent(page, appointmentForm)
    await appointmentForm.getByRole('button', { name: 'Crear Turno' }).click()

    const card = tarjeta(page, clientName)
    await expect(card).toBeVisible()
    await expect(estadoDe(card)).toHaveText('Confirmado')
    await expect(estadoDe(card)).toBeVisible()
    await expect(card).toHaveCSS('background-color', 'rgb(255, 255, 255)')
    await page.screenshot({ path: testInfo.outputPath('agenda-confirmado.png'), fullPage: true })

    await card.getByRole('button', { name: 'Ver turno' }).click()
    const detail = page.getByRole('dialog', { name: clientName })
    await expect(detail.getByText('Confirmado')).toBeVisible()
    await page.screenshot({
      path: testInfo.outputPath('agenda-detalle-confirmado.png'),
      fullPage: true
    })

    await detail.getByRole('button', { name: 'Cancelar turno' }).click()
    const cancelDialog = page.getByRole('alertdialog')
    await cancelDialog.getByRole('button', { name: 'Cancelar turno' }).click()
    await expect(detail.getByText('Cancelado')).toBeVisible()
    await expect(estadoDe(card)).toHaveText('Cancelado')
    await expect(estadoDe(card)).toBeVisible()
    await expect(card).toHaveCSS('background-color', 'rgb(255, 255, 255)')
    await page.screenshot({
      path: testInfo.outputPath('agenda-estados-verde-naranja-rojo.png'),
      fullPage: true
    })

    for (const width of [320, 390, 412, 768, 1440]) {
      await page.setViewportSize({ width, height: 900 })
      await checkNoHorizontalOverflow(page, width)
      await expect(detail).toBeVisible()
    }
    // Additional 720 CSS px reflow probe; this does not verify native browser zoom.
    await page.setViewportSize({ width: 720, height: 900 })
    await checkNoHorizontalOverflow(page, 720)
    await page.screenshot({
      path: testInfo.outputPath('agenda-reflow-720px.png'),
      fullPage: true
    })
  })

  test('mantiene los estados y acciones dentro de cada tarjeta en Semana y otras vistas', async ({
    page,
    request
  }, testInfo) => {
    await page.setViewportSize({ width: 1280, height: 900 })
    let simulateReadOnly = false
    await page.route('**/api/stores/me/subscription', async (route) => {
      if (!simulateReadOnly) {
        await route.continue()
        return
      }
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          data: {
            status: 'suspended',
            plan_name: 'QA',
            current_period_end: null,
            days_left: 0,
            grace_until: null,
            warn: true,
            blocks_writes: true
          }
        })
      })
    })
    const token = await iniciarSesionEnLaAgenda(page)
    const dateKey = sumarDias(await fechaDeHoy(page), 1)
    const api = apiDelPanel(request, token)
    const base = etiqueta(testInfo, 'QA Semana')
    const nombreLargo = `${base} Cliente Con Un Nombre Extendido Para La Agenda`
    const pendiente = `${base} Seña Pendiente`
    const bloqueo = `${base} Bloqueo`
    const agenda = await prepararAgendaPropia(api, base, { conSena: true })
    await turnoDelPanel(api, agenda, { dateKey, hora: '10:00', cliente: nombreLargo })
    await reservaConSena(request, agenda, { dateKey, hora: '11:00', cliente: pendiente })
    await api.post('/appointment-blocks/', {
      staff_id: agenda.staffId,
      starts_at: instanteArgentino(dateKey, '12:00'),
      ends_at: instanteArgentino(dateKey, '12:30'),
      reason: bloqueo
    })

    await abrirFecha(page, dateKey)
    const weekButton = page.getByRole('button', { name: 'Semana', exact: true })
    await weekButton.click()
    const cards = [nombreLargo, pendiente, bloqueo].map((name) => tarjeta(page, name))
    for (const card of cards) await expect(card).toBeVisible()
    const confirmedCard = tarjeta(page, nombreLargo)
    const pendingCard = tarjeta(page, pendiente)
    const blockCard = tarjeta(page, bloqueo)
    await expect(estadoDe(confirmedCard)).toHaveText('Confirmado')
    await expect(estadoDe(pendingCard)).toHaveText('Pendiente de pago')
    await expect(pendingCard.getByTestId('agenda-event-charge-status')).toBeVisible()
    await expect(confirmedCard.getByRole('button', { name: 'Reprogramar turno' })).toBeEnabled()
    await expect(blockCard.getByRole('button')).toHaveCount(0)
    await expect(confirmedCard).toContainText(nombreLargo)

    for (const viewName of ['Semana', 'Mes', 'Lista']) {
      const viewButton = page.getByRole('button', { name: viewName, exact: true })
      if (
        !(await viewButton.getAttribute('aria-pressed')) ||
        (await viewButton.getAttribute('aria-pressed')) !== 'true'
      ) {
        await viewButton.click()
      }
      for (const width of [1280, 1366, 1440]) {
        await page.setViewportSize({ width, height: 900 })
        await expect(viewButton).toHaveAttribute('aria-pressed', 'true')
        await checkNoHorizontalOverflow(page, width)
        for (const [name, card] of [
          [nombreLargo, confirmedCard],
          [pendiente, pendingCard],
          [bloqueo, blockCard]
        ] as const) {
          await expect(card, `${viewName} ${width}px: ${name}`).toBeVisible()
          await assertAgendaCardContentFits(card, `${viewName} ${width}px: ${name}`)
        }
        if (viewName === 'Semana') {
          await page.screenshot({
            path: testInfo.outputPath(`agenda-semana-${width}px.png`),
            fullPage: true
          })
        }
      }
    }

    await page.getByRole('button', { name: 'Día', exact: true }).click()
    for (const width of [1280, 1366, 1440]) {
      await page.setViewportSize({ width, height: 900 })
      await expect(page.getByRole('button', { name: 'Día', exact: true })).toHaveAttribute(
        'aria-pressed',
        'true'
      )
      await expect(
        page.getByRole('region', {
          name: 'Agenda diaria por profesional, desplazable horizontalmente'
        })
      ).toBeVisible()
      await checkNoHorizontalOverflow(page, width)
    }

    await page.getByRole('button', { name: 'Agenda del día', exact: true }).click()
    await expect(tarjeta(page, nombreLargo).getByText('Próximo', { exact: true })).toBeVisible()
    for (const width of ANCHOS_DE_LA_BARRA) await comprobarBarraDeLaAgenda(page, width)
    await page.setViewportSize({ width: 1440, height: 900 })

    simulateReadOnly = true
    await page.reload()
    await expect(page).toHaveURL(EN_LA_AGENDA)
    await expect(page.getByRole('heading', { name: 'Agenda', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Nuevo turno' })).toBeDisabled()
    await abrirFecha(page, dateKey)
    await expect(
      tarjeta(page, nombreLargo).getByRole('button', { name: 'Reprogramar turno' })
    ).toBeDisabled()
  })

  test('ordena el día por hora y distingue confirmado, seña pendiente, cancelado y bloqueo sin depender del color', async ({
    page,
    request
  }, testInfo) => {
    const token = await iniciarSesionEnLaAgenda(page)
    const dateKey = sumarDias(await fechaDeHoy(page), 2)
    const api = apiDelPanel(request, token)
    const base = etiqueta(testInfo, 'QA Orden')
    const agenda = await prepararAgendaPropia(api, base, { conSena: true })

    const confirmado = `${base} Confirmado`
    const bloqueo = `${base} Bloqueo`
    const pendiente = `${base} Seña`
    const cancelado = `${base} Cancelado`
    // Se crean fuera de orden: el orden de la lista tiene que salir de la hora.
    const turnoCancelado = await turnoDelPanel(api, agenda, {
      dateKey,
      hora: '12:00',
      cliente: cancelado
    })
    await api.patch(`/appointments/${turnoCancelado.public_id}/cancel`, {})
    await reservaConSena(request, agenda, { dateKey, hora: '11:00', cliente: pendiente })
    await api.post('/appointment-blocks/', {
      staff_id: agenda.staffId,
      starts_at: instanteArgentino(dateKey, '10:00'),
      ends_at: instanteArgentino(dateKey, '10:30'),
      reason: bloqueo
    })
    await turnoDelPanel(api, agenda, { dateKey, hora: '09:00', cliente: confirmado })

    await abrirFecha(page, dateKey)
    const lista = listaDelDia(page)
    const esperados = [confirmado, bloqueo, pendiente, cancelado]
    for (const nombre of esperados) {
      await expect(tarjeta(lista, nombre)).toBeVisible()
    }

    const textos = await lista.locator('article').allInnerTexts()
    const posiciones = esperados.map((nombre) =>
      textos.findIndex((texto) => texto.includes(nombre))
    )
    expect(posiciones.every((posicion) => posicion >= 0)).toBe(true)
    expect(posiciones, '09:00, 10:00, 11:00 y 12:00 en orden').toEqual(
      [...posiciones].sort((a, b) => a - b)
    )

    // State labels remain readable without relying on the neutral card surface.
    const estados: Array<[string, string]> = [
      [confirmado, 'Confirmado'],
      [pendiente, 'Pendiente de pago'],
      [cancelado, 'Cancelado']
    ]
    const iconos = new Set<string>()
    for (const [nombre, estado] of estados) {
      const estadoDeLaTarjeta = estadoDe(tarjeta(lista, nombre))
      await expect(estadoDeLaTarjeta).toHaveText(estado)
      await expect(estadoDeLaTarjeta).toBeVisible()
      iconos.add(await iconoDeEstado(tarjeta(lista, nombre)))
    }
    expect(iconos.size, `íconos de estado: ${[...iconos].join(' | ')}`).toBe(3)

    // El bloqueo se lee como bloqueo (texto visible) y no ofrece el detalle.
    const cardBloqueo = tarjeta(lista, bloqueo)
    await expect(cardBloqueo).toContainText('Bloqueo de agenda')
    await expect(cardBloqueo.getByRole('button', { name: 'Ver turno' })).toHaveCount(0)

    // #386: "Pendiente" y "Pendiente de pago" usaban el mismo reloj y fondos
    // casi iguales, sin texto visible. La seña pendiente tiene que leerse sin
    // color ni hover: un texto visible que diga pago o seña, o un ícono que no
    // sea el reloj de "Pendiente".
    const cardPendiente = tarjeta(lista, pendiente)
    const textoPendiente = (await textoVisibleSinControles(cardPendiente)).replace(pendiente, '')
    const iconoPendiente = await iconoDeEstado(cardPendiente)
    expect(
      /pago|seña/i.test(textoPendiente) || !iconoPendiente.includes('lucide-clock'),
      `la seña pendiente se distingue de "Pendiente" sin color (ícono "${iconoPendiente}", sin texto visible de pago o seña)`
    ).toBe(true)

    await page.screenshot({ path: testInfo.outputPath('agenda-orden-estados.png'), fullPage: true })
    for (const width of [320, 412]) {
      await page.setViewportSize({ width, height: 900 })
      await checkNoHorizontalOverflow(page, width)
    }
  })

  test('captura el primer viewport móvil con cuatro turnos sintéticos', async ({
    page,
    request
  }, testInfo) => {
    const token = await iniciarSesionEnLaAgenda(page)
    const runDateOffset = 100 + (Number.parseInt(runId.slice(-4), 16) % 500)
    const densityBaseDate = process.env.E2E_DENSITY_BASE_DATE ?? (await fechaDeHoy(page))
    const dateKey = sumarDias(densityBaseDate, runDateOffset)
    const api = apiDelPanel(request, token)
    const base = etiqueta(testInfo, 'QA Densidad')
    const agenda = await prepararAgendaPropia(api, base, { conSena: false })
    await api.patch(`/services/${agenda.serviceId}`, { name: 'Corte de pelo' })
    await api.patch(`/staff/${agenda.staffId}`, { display_name: 'Ana Pérez' })
    const runSuffix = runId.slice(-6)
    const clientes = [
      `Camila Pérez ${runSuffix}`,
      `Martín Díaz ${runSuffix}`,
      `Sofía López ${runSuffix}`,
      `María Fernanda de la Cruz ${runSuffix}`
    ]

    const appointments = await Promise.all(
      clientes.map((cliente, index) =>
        turnoDelPanel(api, agenda, {
          dateKey,
          hora: `${String(9 + index).padStart(2, '0')}:00`,
          cliente
        })
      )
    )
    await api.patch(`/appointments/${appointments[2]!.public_id}/cancel`, {})
    await abrirFecha(page, dateKey)
    await expect(
      page.locator('section[aria-labelledby="agenda-daily-heading"] > ol > li')
    ).toHaveCount(4)
    const captureLabel = process.env.E2E_AGENDA_CAPTURE_LABEL ?? 'final-mockup-after'
    const evidenceDirectory = resolve('test-results/agenda-compact-evidence')
    await mkdir(evidenceDirectory, { recursive: true })
    const dateInput = page.getByLabel('Otra fecha')
    const dateSurface = page.getByTestId('agenda-mobile-date-control')
    const dateTrigger = page.getByRole('button', { name: /Elegir fecha/ })
    await dateInput.evaluate((element) => {
      const input = element as HTMLInputElement & { showPicker?: () => void }
      Object.defineProperty(input, 'showPicker', {
        configurable: true,
        value: () => {
          const calls = Number(input.getAttribute('data-show-picker-calls') ?? '0') + 1
          input.setAttribute('data-show-picker-calls', String(calls))
        }
      })
    })
    await page.setViewportSize({ width: 390, height: 844 })
    await page.mouse.move(1, 1)

    const captureDateState = async (state: string) => {
      const visualState = await dateSurface.evaluate((element) => {
        const style = globalThis.getComputedStyle(element)
        return {
          borderColor: style.borderColor,
          borderRadius: style.borderRadius,
          borderWidth: style.borderWidth,
          boxShadow: style.boxShadow,
          outlineColor: style.outlineColor,
          outlineOffset: style.outlineOffset,
          outlineStyle: style.outlineStyle,
          outlineWidth: style.outlineWidth,
          focused: element.contains(document.activeElement)
        }
      })
      await writeFile(
        resolve(evidenceDirectory, `${captureLabel}-date-${state}-390x844.json`),
        JSON.stringify(visualState, null, 2),
        'utf8'
      )
      await page.screenshot({
        path: resolve(evidenceDirectory, `${captureLabel}-date-${state}-390x844.png`),
        fullPage: false
      })
      return visualState
    }

    await page.getByRole('heading', { name: 'Agenda', exact: true }).click()
    await expect(dateInput).not.toBeFocused()
    const dateRest = await captureDateState('rest')
    expect(dateRest.outlineStyle, 'la fecha no muestra foco en reposo').toBe('none')

    await dateSurface.hover()
    const dateHover = await captureDateState('hover')
    expect(dateHover.focused, 'hover no debe simular foco de teclado').toBe(false)

    await dateSurface.click()
    await expect(dateTrigger).toBeFocused()
    await expect(dateInput).toHaveAttribute('data-show-picker-calls', '1')
    await page.keyboard.press('Escape')
    const datePointerFocus = await captureDateState('pointer-focus')
    expect(datePointerFocus.outlineStyle, 'el foco por puntero sigue visible').not.toBe('none')

    await page.getByRole('button', { name: 'Anterior' }).focus()
    await page.keyboard.press('Tab')
    await expect(dateTrigger).toBeFocused()
    await page.keyboard.press('Enter')
    await expect(dateInput).toHaveAttribute('data-show-picker-calls', '2')
    await page.keyboard.press('Escape')
    const dateKeyboardFocus = await captureDateState('keyboard-focus')
    expect(dateKeyboardFocus.outlineStyle, 'el foco de teclado sigue visible').not.toBe('none')

    // 720 CSS px is the mobile Agenda layout on a desktop-sized browser window.
    await page.setViewportSize({ width: 720, height: 844 })
    const desktopMobileDateTrigger = page.getByRole('button', { name: /Elegir fecha/ })
    await desktopMobileDateTrigger.click()
    await expect(desktopMobileDateTrigger).toBeFocused()
    await expect(dateInput).toHaveAttribute('data-show-picker-calls', '3')
    await page.keyboard.press('Escape')
    await checkNoHorizontalOverflow(page, 720)
    await page.setViewportSize({ width: 390, height: 844 })
    await dateTrigger.tap()
    await expect(dateInput).toHaveAttribute('data-show-picker-calls', '4')
    await page.keyboard.press('Escape')

    await dateInput.fill(dateKey)
    for (const width of [320, 390, 1280]) {
      await page.setViewportSize({ width, height: 844 })
      await page.evaluate(() => globalThis.scrollTo(0, 0))
      const appointmentBoxes = await Promise.all(
        clientes.map(async (clientName) => {
          const card = tarjeta(page, clientName)
          await expect(card).toBeVisible()
          const rowAction = card.getByTestId('agenda-event-row-action')
          await expect(rowAction).toBeVisible()
          expect(
            await rowAction.locator('button, a, [role="button"]').count(),
            `la fila de ${clientName} no debe contener controles interactivos anidados`
          ).toBe(0)
          const actionBox = await rowAction.boundingBox()
          expect(actionBox?.height ?? 0, `objetivo táctil de ${clientName}`).toBeGreaterThanOrEqual(
            48
          )
          const box = await card.boundingBox()
          if (!box) throw new Error(`No se pudo medir la tarjeta de ${clientName}`)
          return {
            top: box.y,
            bottom: box.y + box.height,
            height: box.height
          }
        })
      )
      const viewport = await page.evaluate(() => {
        const visible = (element: Element | undefined): DOMRect | null => {
          if (!element || element.getClientRects().length === 0) return null
          return element.getBoundingClientRect()
        }
        const firstVisible = (selector: string) =>
          [...document.querySelectorAll(selector)].find(
            (element) => element.getClientRects().length > 0
          )
        const header = visible(firstVisible('[data-testid="agenda-header-row"]'))
        const dateNavigation = visible(firstVisible('[aria-label="Navegación de fecha"]'))
        const viewControls = visible(firstVisible('[aria-label="Vista de agenda"]'))
        const listHeading = visible(firstVisible('[data-testid="agenda-daily-list-heading"]'))
        return {
          width: globalThis.innerWidth,
          height: globalThis.innerHeight,
          scrollY: globalThis.scrollY,
          headerControlsHeight: header?.height ?? null,
          dateNavigationHeight: dateNavigation?.height ?? null,
          viewControlsHeight: viewControls?.height ?? null,
          listHeadingHeight: listHeading?.height ?? null
        }
      })
      const averageCardHeight = Number(
        (
          appointmentBoxes.reduce((total, box) => total + box.height, 0) / appointmentBoxes.length
        ).toFixed(2)
      )
      const baselineAverageCardHeight = 257.625
      const density = {
        ...viewport,
        fixtureDate: dateKey,
        runId,
        role: 'store_admin',
        deviceScaleFactor: await page.evaluate(() => globalThis.devicePixelRatio),
        firstCardTop: appointmentBoxes[0]!.top,
        bottomMargin: viewport.height - appointmentBoxes.at(-1)!.bottom,
        syntheticClients: clientes,
        syntheticAppointmentCount: appointmentBoxes.length,
        appointmentRows: appointmentBoxes.map((box, index) => ({
          client: clientes[index],
          top: Number(box.top.toFixed(2)),
          bottom: Number(box.bottom.toFixed(2)),
          height: Number(box.height.toFixed(2))
        })),
        cardHeights: appointmentBoxes.map((box) => Number(box.height.toFixed(2))),
        averageCardHeight,
        baselineAverageCardHeight: width === 390 ? baselineAverageCardHeight : null,
        reductionPercent:
          width === 390
            ? Number(
                (
                  ((baselineAverageCardHeight - averageCardHeight) / baselineAverageCardHeight) *
                  100
                ).toFixed(2)
              )
            : null,
        fullyVisibleAppointmentCount: appointmentBoxes.filter(
          (box) => box.top >= 0 && box.bottom <= viewport.height
        ).length
      }

      await writeFile(
        resolve(evidenceDirectory, `${captureLabel}-${width}x844-density.json`),
        JSON.stringify(density, null, 2),
        'utf8'
      )
      await page.screenshot({
        path: resolve(evidenceDirectory, `${captureLabel}-${width}x844.png`),
        fullPage: false
      })
      await writeFile(
        testInfo.outputPath(`agenda-${width}x844-density.json`),
        JSON.stringify(density, null, 2),
        'utf8'
      )
      await page.screenshot({
        path: testInfo.outputPath(`agenda-${width}x844-viewport.png`),
        fullPage: false
      })
      expect(density).toMatchObject({
        width,
        height: 844,
        scrollY: 0,
        fixtureDate: dateKey,
        runId,
        syntheticClients: clientes,
        syntheticAppointmentCount: 4
      })
      if (width < 768) {
        expect(
          density.fullyVisibleAppointmentCount,
          `${width}px: los cuatro turnos sintéticos deben quedar completos en el primer viewport`
        ).toBe(4)
        expect
          .soft(density.firstCardTop, `${width}px: la primera tarjeta comienza en y=240–260`)
          .toBeGreaterThanOrEqual(240)
        expect
          .soft(density.firstCardTop, `${width}px: la primera tarjeta comienza en y=240–260`)
          .toBeLessThanOrEqual(260)
      }
      if (width === 390) {
        expect
          .soft(density.bottomMargin, 'la fixture conserva al menos 64 px inferiores')
          .toBeGreaterThanOrEqual(64)
      }
      if (width < 768) {
        const dateLabel = page.getByTestId('agenda-mobile-date-control').getByRole('button')
        await expect
          .soft(dateLabel)
          .toHaveText(/^(Lun|Mar|Mié|Jue|Vie|Sáb|Dom)\. \d{2}\/\d{2}\/\d{2}$/)
        const dateFits = await dateLabel.evaluate(
          (element) => element.scrollWidth <= element.clientWidth
        )
        expect.soft(dateFits, 'la fecha compacta no se trunca').toBe(true)
      }
      await checkNoHorizontalOverflow(page, width)
    }
  })

  test('una seña por WhatsApp confirmada en Cobros aparece confirmada en la Agenda', async ({
    page,
    request
  }, testInfo) => {
    const token = await iniciarSesionEnLaAgenda(page)
    const dateKey = sumarDias(await fechaDeHoy(page), 3)
    const api = apiDelPanel(request, token)
    const cliente = etiqueta(testInfo, 'QA Cobro')
    const agenda = await prepararAgendaPropia(api, cliente, { conSena: true })
    await reservaConSena(request, agenda, { dateKey, hora: '11:00', cliente })

    await abrirFecha(page, dateKey)
    await expect(estadoDe(tarjeta(page, cliente))).toHaveText('Pendiente de pago')

    await ir(page, COBROS)
    const nombreEnCobros = page.getByText(cliente, { exact: true })
    await expect(nombreEnCobros).toBeVisible()
    const cardCobro = nombreEnCobros.locator(
      'xpath=ancestor::div[contains(@class,"rounded-2xl")][1]'
    )
    await expect(cardCobro).toContainText('Pendiente de pago')
    await cardCobro.getByRole('button', { name: 'Confirmar pago' }).click()
    const dialogo = page.getByRole('dialog', { name: 'Confirmar pago' })
    await expect(dialogo).toBeVisible()
    await dialogo.getByRole('button', { name: 'Registrar pago' }).click()
    await expect(page.getByText(new RegExp(`Pago registrado: .+ de ${cliente}\\.`))).toBeVisible()
    await expect(dialogo).toBeHidden()
    await page.screenshot({
      path: testInfo.outputPath('cobros-sena-registrada.png'),
      fullPage: true
    })

    await ir(page, AGENDA)
    await expect(page).toHaveURL(EN_LA_AGENDA)
    await abrirFecha(page, dateKey)
    await expect(estadoDe(tarjeta(page, cliente))).toHaveText('Confirmado')
    await page.screenshot({
      path: testInfo.outputPath('agenda-sena-confirmada.png'),
      fullPage: true
    })
  })

  test('el detalle se maneja con teclado y conserva el foco después de cancelar', async ({
    page,
    request
  }, testInfo) => {
    const token = await iniciarSesionEnLaAgenda(page)
    const dateKey = sumarDias(await fechaDeHoy(page), 4)
    const api = apiDelPanel(request, token)
    const cliente = etiqueta(testInfo, 'QA Teclado')
    const agenda = await prepararAgendaPropia(api, cliente, { conSena: false })
    await turnoDelPanel(api, agenda, { dateKey, hora: '10:00', cliente })

    await abrirFecha(page, dateKey)
    const verTurno = tarjeta(listaDelDia(page), cliente).getByTestId('agenda-event-row-action')
    await verTurno.focus()
    const detail = page.getByRole('dialog', { name: cliente })
    await page.keyboard.press('Space')
    await expect(detail).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(detail).toBeHidden()
    await expect(verTurno).toBeFocused()

    await page.keyboard.press('Enter')
    await expect(detail).toBeVisible()
    await expect(detail).toHaveAttribute('aria-modal', 'true')
    const cerrar = detail.getByRole('button', { name: 'Cerrar detalle del turno' })
    await expect(cerrar).toBeFocused()

    // Tab y Shift+Tab dan la vuelta completa sin salir del detalle.
    const enfocables = await detail.locator('a[href], button:not([disabled])').count()
    for (let paso = 1; paso <= enfocables + 1; paso += 1) {
      await page.keyboard.press('Tab')
      expect(await focoDentroDe(detail), `Tab ${paso} sale del detalle`).toBe(true)
    }
    await cerrar.focus()
    for (let paso = 1; paso <= enfocables + 1; paso += 1) {
      await page.keyboard.press('Shift+Tab')
      expect(await focoDentroDe(detail), `Shift+Tab ${paso} sale del detalle`).toBe(true)
    }

    await page.keyboard.press('Escape')
    await expect(detail).toBeHidden()
    await expect(verTurno).toBeFocused()

    // Cancelar desde el detalle: la confirmación queda encima del detalle.
    await page.keyboard.press('Enter')
    await expect(detail).toBeVisible()
    const cancelar = detail.getByRole('button', { name: 'Cancelar turno' })
    await cancelar.focus()
    await page.keyboard.press('Enter')
    const confirmacion = page.getByRole('alertdialog')
    await expect(confirmacion).toBeVisible()
    const volver = confirmacion.getByRole('button', { name: 'Volver' })
    await expect(volver).toBeFocused()
    const volverArriba = await volver.evaluate((boton) => {
      const rect = boton.getBoundingClientRect()
      const arriba = document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2)
      return arriba !== null && boton.contains(arriba)
    })
    expect(volverArriba, 'la confirmación queda tapada por el detalle').toBe(true)

    // Escape con las dos capas abiertas cierra solo la confirmación.
    await page.keyboard.press('Escape')
    await expect(confirmacion).toBeHidden()
    await expect(detail).toBeVisible()
    await expect(cancelar).toBeFocused()

    await page.keyboard.press('Enter')
    await expect(confirmacion).toBeVisible()
    await page.keyboard.press('Tab')
    await expect(confirmacion.getByRole('button', { name: 'Cancelar turno' })).toBeFocused()
    await page.keyboard.press('Enter')
    await expect(confirmacion).toBeHidden()
    await expect(detail.getByText('Cancelado')).toBeVisible()
    await page.screenshot({
      path: testInfo.outputPath('agenda-detalle-tras-cancelar.png'),
      fullPage: true
    })

    // #387: la acción desmonta su propio botón; el foco no puede caer en body.
    const foco = await elementoEnfocado(page)
    expect
      .soft(await focoDentroDe(detail), `foco tras cancelar desde el detalle: quedó en "${foco}"`)
      .toBe(true)
    await page.keyboard.press('Escape')
    await expect(detail, 'Escape cierra el detalle después de la acción').toBeHidden({
      timeout: 3_000
    })
    await expect(verTurno).toBeFocused()
  })

  test('un turno completado pasa a Atendidos con un estado propio', async ({
    page,
    request
  }, testInfo) => {
    const token = await iniciarSesionEnLaAgenda(page)
    // La tienda puede cargar un turno pasado (D-20260925-01): ayer, ya empezado.
    const dateKey = sumarDias(await fechaDeHoy(page), -1)
    const api = apiDelPanel(request, token)
    const cliente = etiqueta(testInfo, 'QA Atendido')
    const agenda = await prepararAgendaPropia(api, cliente, { conSena: false })
    await turnoDelPanel(api, agenda, { dateKey, hora: '10:00', cliente })

    await abrirFecha(page, dateKey)
    const lista = listaDelDia(page)
    const card = tarjeta(lista, cliente)
    await expect(estadoDe(card)).toHaveText('Confirmado')
    const iconoConfirmado = await iconoDeEstado(card)
    await card.getByTestId('agenda-event-row-action').click()
    const detail = page.getByRole('dialog', { name: cliente })
    await expect(detail).toBeVisible()
    await detail.getByRole('button', { name: 'Marcar turno como completado' }).click()
    const confirmacion = page.getByRole('alertdialog')
    await expect(confirmacion).toContainText(cliente)
    await confirmacion.getByRole('button', { name: 'Confirmar', exact: true }).click()
    await expect(confirmacion).toBeHidden()
    await detail.getByRole('button', { name: 'Cerrar detalle del turno' }).click()
    await expect(detail).toBeHidden()

    const atendidos = lista.locator('details').filter({ hasText: /Atendidos \(\d+\)/ })
    await expect(atendidos).toBeVisible()
    await atendidos.locator('summary').click()
    const completado = tarjeta(atendidos, cliente)
    await expect(estadoDe(completado)).toHaveText('Completado')
    expect(await iconoDeEstado(completado), 'completado y confirmado comparten ícono').not.toBe(
      iconoConfirmado
    )
    await page.screenshot({ path: testInfo.outputPath('agenda-atendido.png'), fullPage: true })
  })
})
