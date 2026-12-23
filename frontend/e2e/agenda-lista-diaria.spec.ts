import { expect, test, type APIRequestContext, type Locator, type Page } from '@playwright/test'

test.use({ trace: 'off' })

interface StoreAdminAccount {
  email: string
  password: string
}

interface IsolatedFixture {
  kind: 'shifty-isolated-e2e-v1'
  runId: string
  storeSlug: string
  accounts?: { storeAdmin: StoreAdminAccount }
  storeAdminEmail?: string
  storeAdminPassword?: string
  staffId: string
  services: Array<{ id: string; name: string; durationMinutes: number; price: number }>
}

const fixtureJson = process.env.E2E_FIXTURE_JSON
if (process.env.E2E_ISOLATED !== '1' || !fixtureJson) {
  throw new Error('E2E requiere el fixture generado por npm run e2e:isolated')
}

const fixture = JSON.parse(fixtureJson) as IsolatedFixture
const storeAdmin = fixture.accounts?.storeAdmin ?? {
  email: fixture.storeAdminEmail ?? '',
  password: fixture.storeAdminPassword ?? ''
}
const runId = process.env.E2E_ISOLATED_RUN_ID
if (
  fixture.kind !== 'shifty-isolated-e2e-v1' ||
  !runId ||
  fixture.runId !== runId ||
  fixture.storeSlug !== `qa-e2e-${runId}` ||
  !storeAdmin.email ||
  !storeAdmin.password ||
  fixture.services.length !== 2
) {
  throw new Error('El fixture no pertenece a esta corrida aislada')
}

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

const nextCalendarDate = (dateKey: string) => {
  const [year, month, day] = dateKey.split('-').map(Number)
  return new Date(Date.UTC(year!, month! - 1, day! + 1)).toISOString().slice(0, 10)
}

const createPendingDepositBooking = async (
  request: APIRequestContext,
  dateKey: string,
  retry: number
): Promise<string> => {
  const apiBaseUrl = process.env.E2E_API_URL
  if (!apiBaseUrl) throw new Error('E2E_API_URL no pertenece a esta corrida aislada')

  const loginResponse = await request.post(`${apiBaseUrl}/auth/login`, {
    data: { email: storeAdmin.email, password: storeAdmin.password }
  })
  expect(loginResponse.status()).toBe(200)
  const loginPayload = (await loginResponse.json()) as { data: { access_token: string } }
  const accessToken = loginPayload.data.access_token
  const headers = {
    authorization: `Bearer ${accessToken}`,
    'content-type': 'application/json'
  }

  const whatsappResponse = await request.patch(`${apiBaseUrl}/stores/me`, {
    headers,
    data: { whatsapp_number: '11 5555 0303' }
  })
  expect(whatsappResponse.status(), await whatsappResponse.text()).toBe(200)

  const attempt = `${runId.slice(-6)}-${retry}`
  const clientName = `QA Seña ${attempt}`
  const serviceResponse = await request.post(`${apiBaseUrl}/services/`, {
    headers,
    data: {
      name: clientName,
      duration_minutes: 30,
      price: 1111,
      deposit_mode: 'required',
      deposit_type: 'percent',
      deposit_amount: 30
    }
  })
  expect(serviceResponse.status()).toBe(201)
  const { public_id: serviceId } = (
    (await serviceResponse.json()) as {
      data: { public_id: string }
    }
  ).data

  const staffResponse = await request.post(`${apiBaseUrl}/staff/`, {
    headers,
    data: {
      kind: 'resource',
      display_name: `Recurso QA Seña ${attempt}`,
      service_ids: [serviceId]
    }
  })
  expect(staffResponse.status()).toBe(201)
  const { public_id: staffId } = (
    (await staffResponse.json()) as {
      data: { public_id: string }
    }
  ).data
  for (let day = 0; day <= 6; day += 1) {
    const scheduleResponse = await request.post(`${apiBaseUrl}/staff/${staffId}/schedules`, {
      headers,
      data: { day_of_week: day, start_time: '09:00:00', end_time: '18:00:00' }
    })
    expect(scheduleResponse.ok()).toBeTruthy()
  }

  const bookingResponse = await request.post(`${apiBaseUrl}/public/appointments`, {
    data: {
      service_id: serviceId,
      staff_id: staffId,
      starts_at: new Date(`${dateKey}T11:00:00-03:00`).toISOString(),
      client_name: clientName,
      client_phone: `+54911555500${31 + retry * 2}`,
      client_email: 'qa-agenda-deposit@example.com',
      payment_method: 'manual',
      accepts_terms: true,
      idempotency_key: `agenda-pending-${runId}-${retry}`
    }
  })
  expect(bookingResponse.status()).toBe(201)
  expect(((await bookingResponse.json()) as { data: { status: string } }).data.status).toBe(
    'pending_payment'
  )

  return clientName
}

const assertOrangeButtonsHaveWhiteContent = async (
  page: Page,
  root: Locator = page.locator('body')
) => {
  const orangeButtons = root.locator('button')
  const buttons = await orangeButtons.evaluateAll((elements) =>
    elements.flatMap((element, index) => {
      const button = element as HTMLButtonElement
      const style = globalThis.getComputedStyle(button)
      const rect = button.getBoundingClientRect()
      if (
        rect.width === 0 ||
        rect.height === 0 ||
        style.visibility === 'hidden' ||
        !style.backgroundImage.includes('rgb(188, 75, 9)') ||
        !style.backgroundImage.includes('rgb(165, 60, 6)')
      ) {
        return []
      }
      return [{ index, label: button.innerText.trim() }]
    })
  )

  expect(buttons.length).toBeGreaterThan(0)
  for (const { index, label } of buttons) {
    const button = orangeButtons.nth(index)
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

test.describe('Agenda diaria del panel', () => {
  test('abre la ruta directa, mantiene acciones reales y se adapta a móvil y escritorio', async ({
    page,
    request
  }, testInfo) => {
    await page.goto('/login')
    await page.getByLabel('Email').fill(storeAdmin.email)
    await page.getByLabel('Contraseña', { exact: true }).fill(storeAdmin.password)
    await page.getByRole('button', { name: 'Entrar al Panel' }).click()
    await expect(page).toHaveURL(/\/dashboard(?:\/|$)/)

    await page.goto('/dashboard/calendar')
    await expect(page.getByRole('heading', { name: 'Agenda', exact: true })).toBeVisible()
    const dailyView = page.getByRole('button', { name: 'Agenda del día' })
    await expect(dailyView).toHaveAttribute('aria-pressed', 'true')
    const todayButton = page.getByRole('button', { name: 'Hoy' })
    await expect(todayButton).toHaveAttribute('aria-pressed', 'true')
    await assertOrangeButtonsHaveWhiteContent(page)
    const datePicker = page.getByLabel('Otra fecha')
    await expect(datePicker).toBeVisible()
    await page.screenshot({
      path: testInfo.outputPath('agenda-hoy-seleccionado.png'),
      fullPage: true
    })

    const todayDateKey = await datePicker.inputValue()
    await page.getByRole('button', { name: 'Mañana' }).click()
    const dateKey = await datePicker.inputValue()
    expect(dateKey).toBe(nextCalendarDate(todayDateKey))

    const pendingClientName = await createPendingDepositBooking(request, dateKey, testInfo.retry)
    await page.reload()
    await expect(page.getByRole('heading', { name: 'Agenda', exact: true })).toBeVisible()
    await page.getByLabel('Otra fecha').fill(dateKey)
    const pendingCard = page.locator('article').filter({ hasText: pendingClientName })
    await expect(pendingCard).toBeVisible()
    await expect(pendingCard.getByTestId('agenda-event-status')).toHaveText('Pendiente de pago')
    await expect(pendingCard.getByText('Pendiente de pago', { exact: true })).toBeVisible()
    await expect(pendingCard).toHaveCSS('background-color', 'rgb(255, 240, 213)')
    await page.screenshot({ path: testInfo.outputPath('agenda-pendiente.png'), fullPage: true })

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.getByRole('button', { name: 'Hoy' }).click()
    await expect(page.getByRole('button', { name: 'Hoy' })).toHaveAttribute('aria-pressed', 'true')
    await assertOrangeButtonsHaveWhiteContent(page)
    await page.getByRole('button', { name: 'Mañana' }).click()
    await page.setViewportSize({ width: 412, height: 900 })
    await page.getByLabel('Otra fecha').fill(dateKey)

    await page.getByRole('button', { name: 'Nuevo turno' }).click()
    const appointmentForm = page.locator('form').last()
    await appointmentForm
      .getByRole('combobox', { name: 'Servicio', exact: true })
      .selectOption(fixture.services[0]!.id)
    await appointmentForm.getByLabel('Fecha', { exact: true }).fill(dateKey)
    await appointmentForm
      .getByLabel('Hora', { exact: true })
      .fill(testInfo.retry ? '13:30' : '13:00')
    const clientName = `QA Agenda ${runId.slice(-6)}-${testInfo.retry}`
    await appointmentForm.getByLabel('Nombre del cliente', { exact: true }).fill(clientName)
    await appointmentForm
      .getByLabel('Teléfono', { exact: true })
      .fill(`+54911555500${32 + testInfo.retry * 2}`)
    await assertOrangeButtonsHaveWhiteContent(page, appointmentForm)
    await appointmentForm.getByRole('button', { name: 'Crear Turno' }).click()

    const card = page.locator('article').filter({ hasText: clientName })
    await expect(card).toBeVisible()
    await expect(card.getByTestId('agenda-event-status')).toHaveText('Confirmado')
    await expect(card.getByText('Confirmado', { exact: true })).toBeVisible()
    await expect(card).toHaveCSS('background-color', 'rgb(220, 245, 225)')
    await page.screenshot({ path: testInfo.outputPath('agenda-confirmado.png'), fullPage: true })

    const openDetail = card.getByRole('button', { name: 'Ver turno' })
    await openDetail.focus()
    await page.keyboard.press('Enter')
    const detail = page.getByRole('dialog', { name: clientName })
    await expect(detail.getByRole('button', { name: 'Cerrar detalle del turno' })).toBeFocused()
    await expect(detail.getByText('Confirmado')).toBeVisible()
    await page.screenshot({
      path: testInfo.outputPath('agenda-detalle-confirmado.png'),
      fullPage: true
    })

    await detail.getByRole('button', { name: 'Cancelar turno' }).click()
    const cancelDialog = page.getByRole('alertdialog')
    await expect(cancelDialog).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(cancelDialog).not.toBeVisible()
    await expect(detail).toBeVisible()
    await detail.getByRole('button', { name: 'Cancelar turno' }).click()
    await cancelDialog.getByRole('button', { name: 'Cancelar turno' }).click()
    await expect(detail.getByText('Cancelado')).toBeVisible()
    await expect(card.getByTestId('agenda-event-status')).toHaveText('Cancelado')
    await expect(card.getByText('Cancelado', { exact: true })).toBeVisible()
    await expect(card).toHaveCSS('background-color', 'rgb(255, 218, 218)')
    await page.screenshot({
      path: testInfo.outputPath('agenda-estados-verde-naranja-rojo.png'),
      fullPage: true
    })
    await page.screenshot({ path: testInfo.outputPath('agenda-cancelado.png'), fullPage: true })

    for (const width of [320, 390, 412, 768, 1440]) {
      await page.setViewportSize({ width, height: 900 })
      await checkNoHorizontalOverflow(page, width)
      await expect(detail).toBeVisible()
    }
    // A 720 CSS px viewport matches the layout width of a 1440 px display at 200% zoom.
    await page.setViewportSize({ width: 720, height: 900 })
    await checkNoHorizontalOverflow(page, 720)
    await page.screenshot({
      path: testInfo.outputPath('agenda-reflow-200-equivalent.png'),
      fullPage: true
    })
    await expect(detail.getByRole('button', { name: 'Cerrar detalle del turno' })).toBeFocused()
    await page.keyboard.press('Escape')
    await expect(detail).not.toBeVisible()
    await expect(openDetail).toBeFocused()
  })
})
