import { defineConfig, devices } from '@playwright/test'

const baseURL = 'http://127.0.0.1:13000'
const apiURL = 'http://127.0.0.1:13000/api'

if (process.env.E2E_ISOLATED !== '1') {
  throw new Error('Playwright E2E requiere npm run e2e:isolated')
}
if (process.env.E2E_BASE_URL !== baseURL || process.env.E2E_API_URL !== apiURL) {
  throw new Error('Playwright E2E solo admite las URLs loopback del stack descartable')
}

export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  // Un solo worker: todo el stack comparte la IP de loopback y el rate limit
  // de /auth/ (12 por minuto, docker-compose.yml) es por IP. entrada-agenda.spec
  // reparte su cupo minuto a minuto y eso solo vale si nadie más lo consume a
  // la vez.
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [['github'], ['html', { open: 'never' }]] : 'list',
  use: {
    baseURL,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure'
  },
  projects: [
    { name: 'movil', use: { ...devices['Pixel 7'] } },
    // La entrada a la Agenda se prueba también en escritorio; la reserva
    // pública sigue siendo solo móvil.
    {
      name: 'escritorio',
      use: { ...devices['Desktop Chrome'] },
      testMatch: /entrada-agenda\.spec\.ts$/
    }
  ]
})
