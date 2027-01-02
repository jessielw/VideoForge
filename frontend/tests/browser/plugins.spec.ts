import { test, expect, type Page } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'
import type {
  CatalogPlugin,
  ConfigState,
  ManagedPlugin,
  ManagedPreset,
  PluginCatalog,
  PluginInventory,
} from '../../src/lib/types.ts'
import { authStatus } from './authStatus.ts'

const EMPTY_PRESETS = { video: [], encoder: [], audio: [], template: [], template_defaults: {}, encoder_starters: [] }

function offering(state: CatalogPlugin['state']): PluginCatalog {
  const url = 'https://example.com/plugins.json'
  return {
    repositories: [{ url, name: 'My site', token_set: true, problem: '', left_out: [], plugins: 1 }],
    plugins: [
      {
        id: 'example',
        name: 'Library scan',
        summary: 'Scan after encoding.',
        author: 'Me',
        homepage: '',
        repository: url,
        repository_name: 'My site',
        version: '1.1',
        date: '2026-12-22',
        changes: 'Scans twice as fast.',
        newer: '',
        installed: state === 'new' ? null : '1.0',
        state,
      },
    ],
  }
}

async function fixture(
  page: Page,
  options: {
    installed?: boolean
    enabled?: boolean
    id?: string
    managed?: ManagedPreset[]
    catalog?: PluginCatalog
  } = {},
) {
  const errors: string[] = []
  const calls: { path: string; body: unknown }[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  const plugin: ManagedPlugin = {
    id: options.id ?? 'example',
    name: 'Library scan',
    version: '1.0',
    description: 'Scan after encoding.',
    source: 'plugins/example',
    settings: [
      {
        key: 'url',
        label: 'Server URL',
        type: 'text',
        help: 'Your library server.',
        required: true,
        default: 'http://localhost',
        choices: [],
      },
      { key: 'token', label: 'API key', type: 'password', help: '', required: true, default: null, choices: [] },
      {
        key: 'enabled',
        label: 'Scan enabled',
        type: 'checkbox',
        help: '',
        required: false,
        default: true,
        choices: [],
      },
      { key: 'count', label: 'Retry count', type: 'integer', help: '', required: false, default: 2, choices: [] },
      {
        key: 'when',
        label: 'Scan after',
        type: 'choice',
        help: '',
        required: false,
        default: 'queue',
        choices: ['job', 'queue'],
      },
    ],
    values: { url: 'http://localhost', enabled: true, count: 2, when: 'queue' },
    configured_passwords: ['token'],
    removable: true,
    revision: 'current-revision',
    pending: null,
    enabled: true,
    enabled_at_start: true,
    running: true,
    running_version: '1.0',
    events: ['JobFinished', 'QueueFinished'],
    error: null,
  }
  const managed: ManagedPreset[] = options.managed ?? []
  // what /api/presets says the next start puts back, as the server derives it from the managed list
  const presets = () => ({
    ...EMPTY_PRESETS,
    plugin_stale: managed
      .filter((m) => m.stale)
      .map(({ plugin, kind, key, shipping }) => ({ plugin, kind, key, shipping })),
  })
  const catalog: PluginCatalog = options.catalog ?? { repositories: [], plugins: [] }
  const inventory: PluginInventory = {
    folder: 'plugins',
    items: options.installed ? [plugin] : [],
    failures: [],
    management_enabled: options.enabled ?? true,
    restart: [],
  }
  const config: ConfigState = {
    tools: [],
    roots: [],
    roots_custom: false,
    default_roots: [],
    rule_set: 'manual',
    rule_set_default: 'manual',
    rule_sets: [],
    restart: [],
    index_waits_for_disk: true,
    index_during_video: true,
    sample_quality: false,
    cvvdp_gpu: '',
    cvvdp_screen: 'monitor',
    auto_index: true,
    auto_crop: true,
    naming: {},
    parallel_audio: 2,
    parallel_audio_default: 2,
    delete_work_dir: false,
    delete_work_dir_default: false,
    encoder_priority: 'normal',
    encoder_priority_default: 'normal',
    tool_priority: 'normal',
    tool_priority_default: 'normal',
    priorities: ['normal'],
    records_dir: 'records',
    data_dir: 'D:/VideoForge',
    notifications: [],
    notification_events: [],
    actions: [],
    action_kinds: [],
    action_tokens: { job: {}, queue: {} },
    allow_commands: false,
    custom_audio: [],
    custom_audio_problems: {},
    audio_macros: [],
    subs_first: [],
    subs_kinds: false,
    custom_audio_tools: [],
    plugins: { folder: 'plugins', loaded: [], disabled: [], failures: [] },
  }
  await page.routeWebSocket('**/api/events', () => {})
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url()),
      path = url.pathname
    if (path === '/api/preset-packs/managed/reset' && request.method() === 'POST') {
      const body = request.postDataJSON()
      calls.push({ path, body })
      const found = managed.find((m) => m.key === body.key)!
      Object.assign(found, { state: 'current', update_available: false, stale: false })
      await route.fulfill({
        json: {
          name: found.name,
          presets: presets(),
        },
      })
      return
    }
    if (path.startsWith('/api/plugins/') && request.method() === 'POST' && /catalog|repositories/.test(path)) {
      const body = request.postDataJSON()
      calls.push({ path, body })
      if (path.endsWith('/catalog/install')) {
        catalog.plugins[0].state = 'pending'
        inventory.items = [{ ...plugin, version: body.version, pending: options.installed ? 'replace' : 'install' }]
        await route.fulfill({ json: inventory })
        return
      }
      if (path.endsWith('/remove')) Object.assign(catalog, { repositories: [], plugins: [] })
      else if (!body.token) {
        await route.fulfill({
          status: 422,
          json: { detail: 'It asks for a token, or refuses the one given (HTTP 401)' },
        })
        return
      } else Object.assign(catalog, offering('new'))
      await route.fulfill({ json: catalog })
      return
    }
    if (path === '/api/plugins/preview') {
      expect(request.headers()['content-type']).toBe('application/zip')
      await route.fulfill({
        json: {
          plugin: { ...plugin, version: '2.0', api_version: 1 },
          current: inventory.items.length ? { ...plugin } : null,
          revision: inventory.items.length ? plugin.revision : 'absent',
        },
      })
      return
    }
    if (path === '/api/plugins/import') {
      calls.push({
        path,
        body: { revision: url.searchParams.get('revision'), replace: url.searchParams.get('replace') },
      })
      inventory.items = [
        { ...plugin, version: '2.0', running: !!options.installed, pending: options.installed ? 'replace' : 'install' },
      ]
      inventory.restart = config.restart = ['Plugin changes take effect when VideoForge starts again.']
      await route.fulfill({ json: inventory })
      return
    }
    if (
      ['/api/plugins/enabled', '/api/plugins/settings', '/api/plugins/remove'].includes(path) &&
      request.method() !== 'GET'
    ) {
      const body = request.postDataJSON()
      expect(body.id).toBe(plugin.id)
      calls.push({ path, body })
      if (path.endsWith('/remove')) inventory.items[0].pending = 'remove'
      else if (path.endsWith('/enabled')) inventory.items[0].enabled = body.enabled
      else inventory.items[0].values = { ...inventory.items[0].values, ...body.values }
      inventory.restart = config.restart = ['Plugin changes take effect when VideoForge starts again.']
      await route.fulfill({ json: inventory })
      return
    }
    const responses: Record<string, unknown> = {
      '/api/config/cvvdp': { gpu: '', error: 'No GPU', gpus: [] },
      '/api/auth/status': authStatus,
      '/api/preset-packs/managed': { presets: managed, problems: [] },
      '/api/jobs': [],
      '/api/rule-sets': [],
      '/api/nodes': { nodes: [], default: '' },
      '/api/health': { ok: true, version: 'test' },
      '/api/profiles': { profiles: [{ id: 'default', name: 'Default' }], active: 'default' },
      '/api/presets': presets(),
      '/api/filter-presets': [],
      '/api/config/encoders': [],
      '/api/config/video-options/x264': { dashes: '--', options: [] },
      '/api/config': config,
      '/api/config/tools': [],
      '/api/plugins': inventory,
      '/api/plugins/catalog': catalog,
      '/api/plugins/updates': catalog.plugins.filter((p) => p.state === 'update'),
    }
    if (!(path in responses)) throw new Error(`Unexpected plugin request: ${request.method()} ${path}`)
    await route.fulfill({ json: responses[path] })
  })
  await page.goto('/#/settings')
  await page.getByRole('button', { name: 'Plugins', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Install ZIP' })).toBeVisible()
  return { plugin, inventory, config, calls, errors }
}

async function chooseZip(page: Page) {
  await page.getByRole('button', { name: 'Install ZIP' }).click()
  const dialog = page.getByRole('dialog', { name: 'Install plugin' })
  await dialog
    .locator('input[type=file]')
    .setInputFiles({ name: 'example.zip', mimeType: 'application/zip', buffer: Buffer.from('zip-upload') })
  await expect(dialog.getByText('example · Plugin API 1')).toBeVisible()
  return dialog
}

test('preview requires trust, stages install, configures settings and displays running state after restart', async ({
  page,
}, testInfo) => {
  const { inventory, calls, errors } = await fixture(page)
  const dialog = await chooseZip(page)
  await expect(dialog.getByRole('button', { name: 'Install on restart' })).toBeDisabled()
  expect(calls).toEqual([])
  await dialog.getByRole('checkbox', { name: 'I trust this plugin' }).check()
  await dialog.getByRole('button', { name: 'Install on restart' }).click()
  await expect(dialog).not.toBeVisible()
  await expect(page.getByText(/Installed on next start/)).toBeVisible()
  expect(calls[0]).toEqual({ path: '/api/plugins/import', body: { revision: 'absent', replace: 'false' } })
  await page.getByText('Details and settings', { exact: true }).click()
  await page.getByRole('button', { name: 'Configure Library scan' }).click()
  const settings = page.getByRole('dialog', { name: 'Configure Library scan' })
  await expect(settings.getByLabel('API key')).toHaveValue('')
  await expect(settings.getByLabel('API key')).toHaveAttribute('placeholder', 'Saved password (unchanged)')
  await settings.getByLabel('Server URL').fill('http://library')
  await settings.getByLabel('Retry count').fill('3')
  await settings.getByLabel('Scan after').selectOption('job')
  await settings.getByRole('button', { name: 'Save settings' }).click()
  expect(calls.at(-1)).toEqual({
    path: '/api/plugins/settings',
    body: { id: 'example', values: { url: 'http://library', count: 3, when: 'job' }, reset: [] },
  })
  inventory.items[0] = { ...inventory.items[0], pending: null, running: true, running_version: '2.0' }
  await page.reload()
  await expect(page.getByText(/Running 2.0/)).toBeVisible()
  await page.getByRole('region', { name: 'Plugin manager' }).screenshot({ path: testInfo.outputPath('plugins.png') })
  expect(errors).toEqual([])
})

test('replacement shows both versions; disabling and removal remain pending until restart', async ({ page }) => {
  const { calls, errors } = await fixture(page, { installed: true })
  const manager = page.getByRole('region', { name: 'Plugin manager' })
  await manager.getByRole('checkbox', { name: 'Enabled', exact: true }).uncheck()
  await expect(manager.getByText(/Disabled on next start/)).toBeVisible()
  expect(calls[0]).toEqual({ path: '/api/plugins/enabled', body: { id: 'example', enabled: false } })
  const dialog = await chooseZip(page)
  await expect(dialog.getByText('Replaces version 1.0 with 2.0.', { exact: false })).toBeVisible()
  await dialog.getByRole('checkbox', { name: 'I trust this plugin' }).check()
  await dialog.getByRole('button', { name: 'Replace on restart' }).click()
  await expect(manager.getByText(/Replaced on next start/)).toBeVisible()
  expect(calls.at(-1)).toEqual({ path: '/api/plugins/import', body: { revision: 'current-revision', replace: 'true' } })
  expect(errors).toEqual([])
})

test('removal confirms preserved data and disabled management exposes no active controls', async ({ page }) => {
  const { calls, errors } = await fixture(page, { installed: true })
  await page.getByText('Details and settings', { exact: true }).click()
  await page.getByRole('button', { name: 'Remove Library scan' }).click()
  const dialog = page.getByRole('dialog', { name: 'Remove Library scan?' })
  await expect(dialog.getByText('Its saved settings and data are kept', { exact: false })).toBeVisible()
  await dialog.getByRole('button', { name: 'Remove on restart' }).click()
  await expect(page.getByText(/Removed on next start/)).toBeVisible()
  expect(calls.at(-1)?.path).toBe('/api/plugins/remove')
  expect(errors).toEqual([])
})

test('plugin section is accessible and remote management can be disabled', async ({ page }) => {
  const { errors } = await fixture(page, { installed: true, enabled: false })
  await expect(page.getByRole('button', { name: 'Install ZIP' })).toBeDisabled()
  const manager = page.getByRole('region', { name: 'Plugin manager' })
  await expect(manager.getByRole('checkbox', { name: 'Enabled' })).toBeDisabled()
  const report = await new AxeBuilder({ page }).include('[aria-label="Plugin manager"]').analyze()
  expect(report.violations).toEqual([])
  expect(errors).toEqual([])
})

test('event logger controls work when privacy filters block its name in request URLs', async ({ page }) => {
  const { calls, errors } = await fixture(page, { installed: true, id: 'event_logger' })
  const blocked: string[] = []
  // EasyPrivacy's /event_logger rule aborts the request before it reaches the local API.
  await page.route('**/*event_logger*', async (route) => {
    blocked.push(route.request().url())
    await route.abort('blockedbyclient')
  })
  const manager = page.getByRole('region', { name: 'Plugin manager' })
  const enabled = manager.getByRole('checkbox', { name: 'Enabled', exact: true })
  await expect(manager.getByText(/on next start/)).toHaveCount(0) // running and staying on: nothing pending
  await enabled.uncheck()
  await expect(manager.getByText(/Disabled on next start/)).toBeVisible()
  await enabled.check()
  await expect(manager.getByText(/on next start/)).toHaveCount(0) // back as it started
  expect(calls.slice(0, 2)).toEqual([
    { path: '/api/plugins/enabled', body: { id: 'event_logger', enabled: false } },
    { path: '/api/plugins/enabled', body: { id: 'event_logger', enabled: true } },
  ])
  await manager.getByText('Details and settings', { exact: true }).click()
  await manager.getByRole('button', { name: 'Configure Library scan' }).click()
  const settings = page.getByRole('dialog', { name: 'Configure Library scan' })
  await settings.getByLabel('Server URL').fill('http://library')
  await settings.getByRole('button', { name: 'Save settings' }).click()
  await expect(settings).not.toBeVisible()
  expect(calls.at(-1)?.body).toEqual({ id: 'event_logger', values: { url: 'http://library' }, reset: [] })
  await manager.getByRole('button', { name: 'Remove Library scan' }).click()
  await page
    .getByRole('dialog', { name: 'Remove Library scan?' })
    .getByRole('button', { name: 'Remove on restart' })
    .click()
  await expect(manager.getByText(/Removed on next start/)).toBeVisible()
  expect(calls.at(-1)).toEqual({
    path: '/api/plugins/remove',
    body: { id: 'event_logger', revision: 'current-revision' },
  })
  expect(blocked).toEqual([])
  await expect(manager.getByRole('alert')).toHaveCount(0)
  expect(errors).toEqual([])
})

test('presets a plugin ships: what the next start puts back, and putting one back now', async ({ page }) => {
  const shipped = {
    plugin: 'example',
    kind: 'template',
    group: [] as string[],
    retired: false,
    update_available: false,
  } as const
  const managed: ManagedPreset[] = [
    { ...shipped, key: 'remux', name: 'Example remux', label: 'Example remux', state: 'edited', stale: true },
    { ...shipped, key: 'extra', name: 'Example extra', label: 'Example extra', state: 'removed', stale: true },
    {
      ...shipped,
      key: 'mine',
      name: 'Example mine (2)',
      label: 'Example mine',
      state: 'replaced',
      replaced_by: 'Example mine',
      stale: true,
    },
    { ...shipped, key: 'plain', name: 'Example plain', label: 'Example plain', state: 'current', stale: false },
  ]
  const { calls, errors } = await fixture(page, { installed: true, managed })
  await page.getByRole('button', { name: 'Presets', exact: true }).click()
  const section = page.getByRole('heading', { name: 'Plugin presets' }).locator('..')
  await expect(section).toContainText('4 presets, 3 to look at')
  await expect(section).toContainText('edited; the next start puts it back as shipped')
  await expect(section).toContainText('deleted; the next start puts it back')
  await expect(section).toContainText('your own “Example mine” has its name')
  await expect(section).not.toContainText('Example plain') // as shipped: nothing to do
  const row = (label: string) => section.locator('div.text-xs', { hasText: label })
  await row('Example extra').getByRole('button', { name: 'Put back now' }).click() // nothing of yours: no question
  expect(calls.at(-1)).toEqual({
    path: '/api/preset-packs/managed/reset',
    body: { plugin: 'example', kind: 'template', key: 'extra' },
  })
  await row('Example remux').getByRole('button', { name: 'Put back now' }).click()
  expect(calls.filter((c) => c.path.endsWith('/reset'))).toHaveLength(1) // the first click only asks
  await row('Example remux').getByRole('button', { name: 'Discard my edits?' }).click()
  expect(calls.at(-1)).toEqual({
    path: '/api/preset-packs/managed/reset',
    body: { plugin: 'example', kind: 'template', key: 'remux' },
  })
  await row('Example mine').getByRole('button', { name: 'Put back now' }).click()
  await row('Example mine').getByRole('button', { name: 'Overwrite my preset?' }).click()
  await expect(section).toContainText('4 presets, all as shipped')
  expect(errors).toEqual([])
})

test('presets a plugin ships: Put all back now brings back every deleted one at once', async ({ page }) => {
  const managed: ManagedPreset[] = ['a', 'b', 'c'].map((key) => ({
    plugin: 'example',
    kind: 'template',
    group: [],
    retired: false,
    key,
    name: `Example ${key}`,
    label: `Example ${key}`,
    state: 'removed',
    update_available: false,
    stale: true,
  }))
  const { calls, errors } = await fixture(page, { installed: true, managed })
  await page.getByRole('button', { name: 'Presets', exact: true }).click()
  const section = page.getByRole('heading', { name: 'Plugin presets' }).locator('..')
  await section.getByRole('button', { name: 'Put all back now (3)' }).click()
  await expect
    .poll(() => calls.filter((c) => c.path.endsWith('/reset')).map((c) => c.body))
    .toEqual(['a', 'b', 'c'].map((key) => ({ plugin: 'example', kind: 'template', key })))
  expect(errors).toEqual([])
})

test('presets a plugin ships: Put all back now asks before overwriting edits', async ({ page }) => {
  const managed: ManagedPreset[] = ['a', 'b'].map((key) => ({
    plugin: 'example',
    kind: 'template',
    group: [],
    retired: false,
    key,
    name: `Example ${key}`,
    label: `Example ${key}`,
    state: 'edited',
    update_available: false,
    stale: true,
  }))
  const { calls, errors } = await fixture(page, { installed: true, managed })
  await page.getByRole('button', { name: 'Presets', exact: true }).click()
  const section = page.getByRole('heading', { name: 'Plugin presets' }).locator('..')
  await section.getByRole('button', { name: 'Put all back now (2)' }).click()
  expect(calls.filter((c) => c.path.endsWith('/reset'))).toHaveLength(0)
  await section.getByRole('button', { name: 'Overwrite my changes to 2?' }).click()
  await expect.poll(() => calls.filter((c) => c.path.endsWith('/reset')).length).toBe(2)
  expect(errors).toEqual([])
})

test('presets a plugin ships: a notice outside Settings while some differ, linking to them', async ({ page }) => {
  const managed: ManagedPreset[] = [
    {
      plugin: 'example',
      kind: 'template',
      group: [],
      retired: false,
      key: 'remux',
      name: 'Example remux',
      label: 'Example remux',
      state: 'edited',
      update_available: false,
      stale: true,
      shipping: 'abc',
    },
  ]
  const { errors } = await fixture(page, { installed: true, managed })
  const notice = page.getByRole('status').filter({ hasText: 'differs from what the plugin ships' })
  await expect(notice).toHaveCount(0) // not on Settings, which lists them itself
  await page.getByRole('button', { name: 'Log', exact: true }).click()
  await expect(notice).toContainText('example: 1 preset differs from what the plugin ships')
  await notice.getByRole('button', { name: 'Review' }).click()
  await expect(page.getByRole('heading', { name: 'Plugin presets' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Plugin presets' }).locator('..')).toBeFocused()
  expect(errors).toEqual([])
})

test('a repository is added with its token, then installs a plugin on restart', async ({ page }) => {
  const { calls, errors } = await fixture(page)
  const manager = page.getByRole('region', { name: 'Plugin manager' })
  const form = manager.getByRole('form', { name: 'Add a repository' })
  await form.getByLabel('Address of its plugins.json').fill('https://example.com/plugins.json')
  await form.getByRole('button', { name: 'Add repository' }).click()
  await expect(form.getByRole('alert')).toContainText('asks for a token')
  await form.getByLabel('Token (private repositories)').fill('secret')
  await form.getByRole('button', { name: 'Add repository' }).click()
  await expect(manager.getByText('1 plugin, read with a token')).toBeVisible()
  await expect(form.getByLabel('Token (private repositories)')).toHaveValue('')
  await manager.getByRole('button', { name: 'Install Library scan' }).click()
  await page
    .getByRole('dialog', { name: 'Install Library scan?' })
    .getByRole('button', { name: 'Install on restart' })
    .click()
  await expect(manager.getByText('Changes on next start', { exact: true })).toBeVisible()
  expect(calls.at(-1)).toEqual({
    path: '/api/plugins/catalog/install',
    body: { repository: 'https://example.com/plugins.json', id: 'example', version: '1.1' },
  })
  await manager.getByRole('button', { name: 'Remove My site' }).click()
  await expect(manager.getByText('No repository added yet.')).toBeVisible()
  expect(errors).toEqual([])
})

test('an update is pointed out on every page, shows what changed, and is accessible', async ({ page }, testInfo) => {
  const { errors } = await fixture(page, { installed: true, catalog: offering('update') })
  await page.goto('/#/queue')
  const notice = page.getByRole('status').filter({ hasText: 'Plugin update' })
  await expect(notice).toContainText('Library scan 1.1')
  await notice.getByRole('button', { name: 'Review' }).click()
  const manager = page.getByRole('region', { name: 'Plugin manager' })
  await expect(manager.getByText('1.0 installed, 1.1 available')).toBeVisible()
  const report = await new AxeBuilder({ page }).include('[aria-label="Plugin manager"]').analyze()
  expect(report.violations).toEqual([])
  await manager.screenshot({ path: testInfo.outputPath('repositories.png') })
  await manager.getByRole('button', { name: 'Update Library scan' }).click()
  const dialog = page.getByRole('dialog', { name: 'Update Library scan?' })
  await expect(dialog.getByText('Scans twice as fast.')).toBeVisible()
  await dialog.screenshot({ path: testInfo.outputPath('update.png') })
  await dialog.getByRole('button', { name: 'Update on restart' }).click()
  await expect(manager.getByText(/Replaced on next start/)).toBeVisible()
  await page.goto('/#/queue')
  await expect(notice).toHaveCount(0)
  expect(errors).toEqual([])
})

test('a dismissed update notice stays away until there is another version', async ({ page }) => {
  const catalog = offering('update')
  await fixture(page, { installed: true, catalog })
  await page.goto('/#/queue')
  const notice = page.getByRole('status').filter({ hasText: 'Plugin update' })
  await notice.getByRole('button', { name: 'Dismiss' }).click()
  await page.reload()
  await expect(page.getByRole('navigation').first()).toBeVisible()
  await expect(notice).toHaveCount(0)
  catalog.plugins[0].version = '1.2'
  await page.reload()
  await expect(notice).toContainText('Library scan 1.2')
})
