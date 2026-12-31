import { expect, type Page } from '@playwright/test'

/**
 * Anchos de escritorio de la barra de la Agenda. 1536 px es el corte `2xl`,
 * donde deja de apilarse: ahí y en 1920 px "Nuevo turno" tapaba el título
 * "Agenda" (producción, 2026-12-31), porque la barra no entraba en una fila.
 */
export const ANCHOS_DE_LA_BARRA = [1280, 1535, 1536, 1920, 2560] as const

/**
 * Mide la barra dibujada, no sus clases. El título se mide por su texto y no
 * por su caja: al achicarse, la caja del `h2` queda bien y el texto se sale.
 */
export const comprobarBarraDeLaAgenda = async (page: Page, width: number) => {
  await page.setViewportSize({ width, height: 900 })
  const medidas = await page.getByTestId('agenda-header-row').evaluate((fila) => {
    const titulo = fila.querySelector('h2')
    const boton = fila.querySelector('button')
    const barra = fila.parentElement
    if (!titulo || !boton || !barra) throw new Error('La barra de la Agenda cambió de estructura')
    const texto = document.createRange()
    texto.selectNodeContents(titulo)
    const limite = barra.getBoundingClientRect()
    return {
      separacion: boton.getBoundingClientRect().left - texto.getBoundingClientRect().right,
      fuera: [...barra.querySelectorAll('button, input')].filter((control) => {
        const caja = control.getBoundingClientRect()
        return caja.left < limite.left || caja.right > limite.right
      }).length
    }
  })
  expect(
    medidas.separacion,
    `${width}px: "Nuevo turno" no debe tapar el título "Agenda"`
  ).toBeGreaterThanOrEqual(8)
  expect(medidas.fuera, `${width}px: controles fuera de la barra`).toBe(0)
}
