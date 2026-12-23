import { test, expect, type Page, type Route } from '@playwright/test'
import type { AppearanceSettings } from '../../src/lib/appearance.ts'
import { authStatus } from './authStatus.ts'

// A server with two profiles, "one" (active) and "two", and the look each has saved.
async function fixture(page: Page, looks: Record<string, AppearanceSettings | null>) {
  const profiles = {
    profiles: [
      { id: 'one', name: 'One' },
      { id: 'two', name: 'Two' },
    ],
    active: 'one',
  }
  const saved: AppearanceSettings[] = []
  const presets = {
    video: [],
    encoder: [],
    audio: [],
    template: [],
    template_defaults: {},
    encoder_starters: [],
  }
  const config = () => ({ tools: [], notification_events: [], appearance: looks[profiles.active] })
  await page.routeWebSocket('**/api/events', () => {})
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (path === '/api/config' && request.method() === 'PUT') {
      looks[profiles.active] = request.postDataJSON().appearance
      saved.push(request.postDataJSON().appearance)
    }
    const switched = path.match(/^\/api\/profiles\/([^/]+)\/activate$/)
    if (switched) {
      profiles.active = switched[1]
      return route.fulfill({ json: { ...profiles, config: config(), presets } })
    }
    const responses: Record<string, unknown> = {
      '/api/auth/status': authStatus,
      '/api/config': config(),
      '/api/config/encoders': [],
      '/api/config/tools': [],
      '/api/filter-presets': [],
      '/api/health': { ok: true, version: 'test' },
      '/api/jobs': [],
      '/api/plugins/updates': [],
      '/api/preset-packs/managed': { presets: [], problems: [] },
      '/api/presets': presets,
      '/api/profiles': profiles,
      '/api/rule-sets': [],
    }
    if (path in responses) return route.fulfill({ json: responses[path] })
    return route.fulfill({ status: 404, json: { detail: `not mocked: ${path}` } })
  })
  return saved
}

const look = (changes: Partial<AppearanceSettings> = {}): AppearanceSettings => ({
  mode: 'system',
  palette: 'gold',
  radius: 'default',
  density: 'default',
  accent: null,
  oled: false,
  ...changes,
})
const background = (page: Page) => page.evaluate(() => getComputedStyle(document.body).backgroundColor)
const section = (page: Page) => page.getByRole('region', { name: 'Appearance' })
async function open(page: Page, tab = 'appearance') {
  await page.addInitScript((id) => localStorage.setItem('videoforge.settingsTab', id), tab)
  await page.goto('/#/settings')
}

test('a chosen look is saved in the profile and is still shown after a reload', async ({ page }) => {
  const saved = await fixture(page, { one: null, two: null })
  await open(page)
  const gold = await background(page)
  await section(page).getByRole('radio', { name: 'Ocean' }).click()
  await expect.poll(() => background(page)).not.toBe(gold)
  const ocean = await background(page)
  await section(page).getByRole('radio', { name: 'Dark' }).click()
  await section(page).getByRole('radio', { name: 'Compact' }).click()
  await expect.poll(() => saved.at(-1)).toEqual(look({ mode: 'dark', palette: 'ocean', density: 'compact' }))
  await section(page).getByRole('radio', { name: 'Light' }).click()
  await expect.poll(() => saved.at(-1)?.mode).toBe('light')

  await page.reload()
  await expect(section(page).getByRole('radio', { name: 'Ocean' })).toBeChecked()
  await page.waitForLoadState('networkidle')
  expect(await background(page)).toBe(ocean)
})

test('each profile shows its own look, and one with none the default', async ({ page }) => {
  await fixture(page, { one: look({ palette: 'rose', mode: 'dark', accent: '#123456' }), two: null })
  await open(page, 'profiles')
  const html = page.locator('html')
  await expect(html).toHaveAttribute('data-palette', 'rose')
  await expect(html).toHaveClass(/dark/)
  const switchTo = (name: string) =>
    page.getByRole('listitem').filter({ hasText: name }).getByRole('button', { name: 'Switch' }).click()
  await switchTo('Two')
  await expect(html).not.toHaveAttribute('data-palette')
  await expect(html).not.toHaveClass(/dark/)
  await page.reload() // the look cached for profile One isn't taken for this one's
  await page.waitForLoadState('networkidle')
  await expect(html).not.toHaveAttribute('data-palette')
  await switchTo('One')
  await expect(html).toHaveAttribute('data-palette', 'rose')
  await expect(html).toHaveClass(/dark/)
})

test("a look kept only in this browser becomes the profile's, once", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('videoforge.palette', 'forest'))
  const saved = await fixture(page, { one: null, two: null })
  await open(page, 'profiles')
  await expect.poll(() => saved).toEqual([look({ palette: 'forest' })])
  await page.getByRole('listitem').filter({ hasText: 'Two' }).getByRole('button', { name: 'Switch' }).click()
  await expect(page.locator('html')).not.toHaveAttribute('data-palette')
  await page.reload() // the init script puts the old look back, as another browser would have it
  await page.waitForLoadState('networkidle')
  await expect(page.locator('html')).not.toHaveAttribute('data-palette')
  expect(saved).toHaveLength(1)
})

test("discarding a look that couldn't be saved goes back to the profile's, and later ones save", async ({ page }) => {
  const saved = await fixture(page, { one: look({ palette: 'rose' }), two: null })
  const refuse = (route: Route) =>
    route.request().method() === 'PUT'
      ? route.fulfill({ status: 500, json: { detail: 'disk full' } })
      : route.fallback()
  await page.route('**/api/config', refuse)
  await open(page)
  const html = page.locator('html')
  await expect(html).toHaveAttribute('data-palette', 'rose')
  await section(page).getByRole('radio', { name: 'Ocean' }).click()
  await expect(page.getByText('disk full')).toBeVisible()
  await section(page).getByRole('radio', { name: 'Forest' }).click() // waits behind the failed one
  await expect(html).toHaveAttribute('data-palette', 'forest')
  await page.unroute('**/api/config', refuse)
  await page.getByRole('button', { name: /^Discard/ }).click()
  await expect(html).toHaveAttribute('data-palette', 'rose')
  await section(page).getByRole('radio', { name: 'Slate' }).click()
  await expect.poll(() => saved).toEqual([look({ palette: 'slate' })])
})
