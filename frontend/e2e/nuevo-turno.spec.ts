import { expect, test, type Page } from '@playwright/test'

import { reservarCupoAuth } from './support/authBudget'

// Sin traza: guardaría lo tipeado en el login (ver agenda-lista-diaria.spec.ts).
test.use({ trace: 'off' })

interface Fixture {
  accounts?: { storeAdmin?: { email: string; password: string } }
  services: Array<{ id: string }>
}

const fixture = JSON.parse(process.env.E2E_FIXTURE_JSON ?? '{}') as Fixture
const apiUrl = process.env.E2E_API_URL
const admin = fixture.accounts?.storeAdmin
if (process.env.E2E_ISOLATED !== '1' || !apiUrl || !admin?.email.endsWith('@example.com')) {
  throw new Error('E2E requiere el fixture generado por npm run e2e:isolated')
}

const AGENDA = '/dashboard/calendar'

const iniciarSesion = async (page: Page): Promise<string> => {
  await reservarCupoAuth(page)
  await page.goto(AGENDA)
  await page.getByLabel('Email', { exact: true }).fill(admin.email)
  await page.getByLabel('Contraseña', { exact: true }).fill(admin.password)
  await reservarCupoAuth(page)
  const login = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/auth/login')
  await page.getByRole('button', { name: /Entrar al Panel/ }).click()
  const { data } = (await (await login).json()) as { data: { access_token: string } }
  await expect(page.getByRole('heading', { name: 'Agenda', exact: true })).toBeVisible()
  return data.access_token
}

const pasadoManana = () => {
  const local = new Date(Date.now() - 3 * 3_600_000 + 2 * 86_400_000)
  return local.toISOString().slice(0, 10)
}

test('un cliente conocido se encuentra con otro formato y no se duplica su ficha', async ({
  page,
  request
}, testInfo) => {
  test.setTimeout(150_000)
  const token = await iniciarSesion(page)
  const headers = { authorization: `Bearer ${token}` }
  const abonado = String(Math.floor(Math.random() * 100_000_000)).padStart(8, '0')
  const guardado = `54911${abonado}`
  const cliente = `QA Conocida ${abonado}`
  const alta = await request.post(`${apiUrl}/appointments/`, {
    headers,
    data: {
      service_id: fixture.services[0]!.id,
      // Pasado: no ocupa los horarios que usan los otros specs.
      starts_at: new Date(Date.now() - 30 * 86_400_000).toISOString(),
      client_name: cliente,
      client_phone: guardado,
      idempotency_key: `e2e-conocida-${abonado}`,
      allow_outside_schedule: true
    }
  })
  expect(alta.ok(), `alta previa: HTTP ${alta.status()}`).toBe(true)

  await page.setViewportSize({ width: 320, height: 640 })
  await page.getByRole('button', { name: 'Nuevo turno' }).click()
  const dialogo = page.getByRole('dialog', { name: 'Nuevo turno' })
  const telefono = dialogo.getByLabel('Teléfono', { exact: true })
  await expect(telefono).toBeFocused()

  // Sin desborde, letra de 16 px, objetivos de 44 px y "Crear" siempre a la vista.
  for (const [width, height] of [
    [320, 640],
    [390, 500],
    [768, 900],
    [1280, 900]
  ] as const) {
    await page.setViewportSize({ width, height })
    await expect(dialogo.getByRole('button', { name: 'Crear Turno' })).toBeInViewport({ ratio: 1 })
    const medidas = await dialogo.evaluate((el) => ({
      desborde: Math.max(
        el.ownerDocument.documentElement.scrollWidth - el.ownerDocument.defaultView!.innerWidth,
        ...[el, ...el.querySelectorAll('form, form > div')].map(
          (n) => n.scrollWidth - n.clientWidth
        )
      ),
      letra: Math.min(
        ...[...el.querySelectorAll('input, select')].map((n) =>
          Number.parseFloat(el.ownerDocument.defaultView!.getComputedStyle(n).fontSize)
        )
      ),
      alto: Math.min(
        ...[...el.querySelectorAll('input, select, button')].map(
          (n) => n.getBoundingClientRect().height
        )
      )
    }))
    expect(medidas.desborde, `desborde a ${width}`).toBeLessThanOrEqual(0)
    expect(medidas.letra, `letra a ${width}`).toBeGreaterThanOrEqual(16)
    expect(medidas.alto, `alto a ${width}`).toBeGreaterThanOrEqual(44)
  }
  await page.setViewportSize({ width: 390, height: 844 })

  await telefono.fill(`011 15 ${abonado.slice(0, 4)}-${abonado.slice(4)}`)
  await dialogo.getByRole('button', { name: new RegExp(cliente) }).click()
  await expect(telefono).toHaveValue(guardado)
  await expect(dialogo.getByLabel('Nombre del cliente')).toHaveValue(cliente)
  await expect(dialogo.getByText('.noreply')).toHaveCount(0)

  await dialogo
    .getByRole('combobox', { name: 'Servicio', exact: true })
    .selectOption(fixture.services[0]!.id)
  await dialogo.getByLabel('Fecha', { exact: true }).fill(pasadoManana())
  const horarios = dialogo.getByRole('group', { name: 'Horarios libres' }).getByRole('button')
  // El último sugerido: los otros specs reservan más temprano.
  const horario = horarios.last()
  const hora = await horario.innerText()
  await horario.click()
  await expect(dialogo.getByLabel('Hora', { exact: true })).toHaveValue(hora)
  await page.screenshot({ path: testInfo.outputPath('nuevo-turno-listo.png') })

  // 2026-12-30: el turno se guarda, la respuesta se pierde y editar antes de
  // reintentar creaba otro. Se repite el mismo pedido y queda un solo turno.
  const pedidos: unknown[] = []
  await page.route(
    (url) => url.pathname === '/api/appointments/',
    async (route) => {
      if (route.request().method() !== 'POST') return route.continue()
      pedidos.push(route.request().postDataJSON())
      if (pedidos.length > 1) return route.continue()
      expect((await route.fetch()).status()).toBe(201)
      return route.abort('connectionreset')
    }
  )
  await dialogo.getByRole('button', { name: 'Crear Turno' }).click()
  await expect(dialogo.getByRole('alert')).toContainText('No sabemos si el turno se creó')
  await expect(dialogo.getByLabel('Hora', { exact: true })).toBeDisabled()
  await page.screenshot({ path: testInfo.outputPath('nuevo-turno-sin-respuesta.png') })
  await dialogo.getByRole('button', { name: 'Reintentar' }).click()
  await expect(dialogo).toBeHidden()
  expect(pedidos).toHaveLength(2)
  expect(pedidos[0]).toMatchObject({ client_phone: guardado, client_id: expect.any(String) })
  expect(pedidos[1]).toEqual(pedidos[0])
  await expect(page.getByRole('button', { name: 'Nuevo turno' })).toBeFocused()

  // 2026-12-29: un margen heredado de la Agenda (`space-y-*`) achicaba el fondo
  // del detalle y dejaba una franja clara al pie de la pantalla.
  await page.getByLabel(/^Otra fecha/).fill(pasadoManana())
  const turnos = page.getByRole('article').filter({ hasText: cliente })
  await expect(turnos).toHaveCount(1)
  await turnos.getByRole('button', { name: 'Ver turno' }).click()
  const detalle = page.getByRole('dialog', { name: cliente })
  for (const [width, height] of [
    [320, 640],
    [390, 400],
    [1280, 900]
  ] as const) {
    await page.setViewportSize({ width, height })
    await expect(detalle).toBeInViewport({ ratio: 1 })
    const fondo = await detalle.locator('..').boundingBox()
    expect(fondo, `fondo del detalle a ${width}`).toEqual({ x: 0, y: 0, width, height })
  }
  await page.screenshot({ path: testInfo.outputPath('detalle-fondo.png') })

  const fichas = await request.get(`${apiUrl}/users/`, {
    headers,
    params: { role: 'client', q: abonado }
  })
  expect(((await fichas.json()) as { data: unknown[] }).data).toHaveLength(1)
})
