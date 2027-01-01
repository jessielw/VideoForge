import { test, expect, type Page, type WebSocketRoute } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'
import type { JobSummary, Machine, MachineUsage, NodesState } from '../../src/lib/types.ts'
import { authStatus } from './authStatus.ts'

const KEY = '0123456789ab.secretsecretsecretsecretsecretsecret'
const limits = { enabled: false, total: 2, limit_samples: false, encoders: { x264: { cap: 2, run_alone: false } } }
const machine = (id: string, extra: Partial<Machine> = {}): Machine => ({
  id,
  name: id,
  local: false,
  enabled: true,
  takes: { encoders: null, min_resolution: '', max_resolution: '' },
  online: true,
  problem: '',
  seen: 1,
  tag: id,
  access: 'same',
  rules: [],
  concurrency: limits,
  cache_gb: 200,
  version: 'test',
  windows: false,
  work_root: null,
  rule_sets: [{ id: 'manual', version: 'test', problem: '' }],
  tools: { x264: 'x264 0.165' },
  ...extra,
})
const local = machine('local', { name: 'This machine', local: true, concurrency: null, tools: {} })

const job = (id: string, extra: Partial<JobSummary> = {}): JobSummary => ({
  id,
  name: `${id}.mkv`,
  label: '',
  group: null,
  group_name: '',
  source: `D:\\${id}.mkv`,
  rule_set: 'manual',
  status: 'ready',
  progress: null,
  issue: '',
  issue_counts: { block: 0, warn: 0 },
  output: null,
  encoder: 'x264',
  crop: null,
  custom_script: false,
  pause_after_pass1: false,
  indexed: false,
  source_facts: null,
  index_error: '',
  index_held: false,
  sample_waiting: false,
  sample_error: '',
  searching: false,
  search_error: '',
  optimizing: false,
  optimize_error: '',
  audio: [],
  subs: 0,
  node: '',
  on_node: null,
  ran_on: '',
  offline: false,
  ...extra,
})

async function fixture(page: Page, nodes: Machine[], jobs: JobSummary[] = []) {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  const state: NodesState = { nodes, default: '' }
  const usage: Record<string, MachineUsage | null> = {}
  const calls: { method: string; path: string; body: Record<string, unknown> }[] = []
  let socket: WebSocketRoute | undefined
  await page.routeWebSocket('**/api/events', (ws) => {
    socket = ws
  })
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const method = request.method()
    const path = new URL(request.url()).pathname
    const body = method === 'GET' ? {} : (request.postDataJSON() ?? {})
    if (method !== 'GET') calls.push({ method, path, body })
    const replies: Record<string, unknown> = {
      '/api/jobs': jobs,
      '/api/auth/status': authStatus,
      '/api/health': { ok: true, version: 'test' },
      '/api/profiles': { profiles: [{ id: 'default', name: 'Default' }], active: 'default' },
      '/api/plugins/updates': [],
      '/api/presets': { video: [], encoder: [], audio: [], template: [], template_defaults: {}, encoder_starters: [] },
      '/api/rule-sets': [],
      '/api/config/encoders': [],
      '/api/filter-presets': [],
      '/api/settings': { output_dir: '', last_dir: '' },
      '/api/config': {
        tools: [],
        roots: [],
        default_roots: [],
        rule_sets: [],
        restart: [],
        priorities: [],
        notifications: [],
        notification_events: [],
        actions: [],
        action_kinds: [],
        custom_audio: [],
        audio_macros: [],
        subs_first: [],
        naming: {},
      },
      '/api/config/tools': [],
      '/api/nodes': state,
      '/api/jobs/node': { updated: body.ids, skipped: {} },
    }
    if (path === '/api/nodes' && method === 'POST') {
      state.nodes.push(machine('new', { name: body.name, access: body.access, online: false, seen: null }))
      return route.fulfill({ json: { ...state, id: 'new', key: KEY } })
    }
    if (path === '/api/nodes/usage') return route.fulfill({ json: usage })
    if (path === '/api/nodes/order') state.nodes.sort((a, b) => body.ids.indexOf(a.id) - body.ids.indexOf(b.id))
    else if (path === '/api/nodes/default') state.default = body.node
    else if (path.endsWith('/test'))
      return route.fulfill({ json: { ok: false, node_path: '/mnt/media', error: "The node doesn't have this folder" } })
    else if (/^\/api\/nodes\/\w+$/.test(path)) {
      const id = path.split('/').at(-1)
      if (method === 'PATCH' && body.name === 'taken')
        return route.fulfill({ status: 422, json: { detail: "There's already a machine named taken" } })
      if (method === 'DELETE') state.nodes = state.nodes.filter((n) => n.id !== id)
      else
        Object.assign(
          state.nodes.find((n) => n.id === id)!,
          body,
        )
    }
    if (path.startsWith('/api/nodes')) return route.fulfill({ json: state })
    // An opened job stays loading: these tests read the list
    if (/^\/api\/jobs\/\w+$/.test(path) && method === 'GET') return
    return route.fulfill({ json: replies[path] ?? {} })
  })
  return { errors, calls, state, usage, tell: (event: object) => socket!.send(JSON.stringify(event)) }
}

async function settings(page: Page) {
  await page.addInitScript(() => localStorage.setItem('videoforge.settingsTab', 'nodes'))
  await page.goto('/#/settings')
  await expect(page.getByRole('heading', { name: 'Machines', exact: true })).toBeVisible()
}

test('a node is added: its command shows once, and the page says when it connects', async ({ page }) => {
  const { errors, calls, state, tell } = await fixture(page, [local])
  await settings(page)
  await expect(page.getByLabel('New jobs run on')).toHaveCount(0) // one machine: nothing to choose
  await page.getByRole('button', { name: 'Add node…' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Name').fill('encoder-1')
  await dialog.getByLabel('No shared storage').check()
  await dialog.getByRole('button', { name: 'Add', exact: true }).click()
  expect(calls.at(-1)).toMatchObject({ path: '/api/nodes', body: { name: 'encoder-1', access: 'transfer' } })
  await expect(dialog.locator('code').first()).toHaveText(
    `videoforge node --hub http://127.0.0.1:5178 --key ${KEY} --name "encoder-1"`,
  )
  await expect(dialog.getByText("Change 127.0.0.1 to this computer's address")).toBeVisible()
  await expect(dialog.getByRole('status')).toHaveText('Waiting for encoder-1 to connect…')
  expect((await new AxeBuilder({ page }).include('[role="dialog"]').analyze()).violations).toEqual([])
  state.nodes[1].online = true
  tell({ type: 'nodes' })
  await expect(dialog.getByRole('status')).toHaveText('encoder-1 is connected.')
  await dialog.getByRole('button', { name: 'Done' }).click()
  await expect(page.getByText(KEY)).toHaveCount(0)
  await expect(page.getByRole('listitem', { name: 'encoder-1' })).toContainText('Online')
  await page.getByLabel('New jobs run on').selectOption('encoder-1')
  expect(calls.at(-1)).toMatchObject({ path: '/api/nodes/default', body: { node: 'new' } })
  expect(errors).toEqual([])
})

test('machines are ordered, turned off, set up and removed', async ({ page }) => {
  const { errors, calls } = await fixture(page, [local, machine('a'), machine('b', { online: false })])
  await settings(page)
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([])
  const up = page.getByRole('button', { name: 'Move a up' })
  await up.click()
  expect(calls.at(-1)).toMatchObject({ path: '/api/nodes/order', body: { ids: ['a', 'local', 'b'] } })
  await expect(page.getByText('a is now 1 of 3')).toBeAttached()
  await expect(up).toBeFocused() // at the top it does nothing, but keeps the focus
  await page.getByLabel('This machine takes jobs').click()
  expect(calls.at(-1)).toMatchObject({ path: '/api/nodes/local', body: { enabled: false } })
  await expect(page.getByRole('listitem', { name: 'This machine' })).toContainText('Off')

  await page.getByRole('button', { name: 'Set up a' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Mapped paths').check()
  await dialog.getByLabel('Folder 1 on this machine').fill('Z:\\media')
  await dialog.getByLabel('Folder 1 on the node').fill('/mnt/media')
  await dialog.getByRole('button', { name: 'Test' }).click()
  await expect(dialog.getByText("The node doesn't have this folder (/mnt/media)")).toBeVisible()
  expect(calls.at(-2)).toMatchObject({
    path: '/api/nodes/a',
    body: { access: 'mapped', rules: [{ hub: 'Z:\\media', node: '/mnt/media' }] },
  })
  await dialog.getByLabel('Run multiple jobs at once').check()
  await dialog.getByLabel('Total').fill('3')
  await dialog.getByLabel('Name').fill('taken')
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(dialog.getByRole('alert')).toHaveText("There's already a machine named taken")
  await dialog.getByLabel('Name').fill('main')
  expect((await new AxeBuilder({ page }).include('[role="dialog"]').analyze()).violations).toEqual([])
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(dialog).toHaveCount(0)
  expect(calls.at(-1)!.body).toMatchObject({ name: 'main', concurrency: { enabled: true, total: 3 } })

  await page.getByRole('button', { name: 'Remove b' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Remove' }).click()
  await expect(page.getByRole('listitem', { name: 'b', exact: true })).toHaveCount(0)
  expect(errors).toEqual([])
})

test('a machine is limited to some jobs, this one too', async ({ page }) => {
  const { errors, calls } = await fixture(page, [local, machine('a')])
  await settings(page)
  await page.getByRole('button', { name: 'Set up a' }).click()
  const dialog = page.getByRole('dialog')
  const encoders = dialog.getByRole('group', { name: 'Encoders it takes' })
  for (const box of await encoders.getByRole('checkbox').all()) await expect(box).toBeChecked()
  for (const name of ['x264', 'VP8', 'VP9', 'SVT-AV1', 'SVT-AV1-HDR', 'Remux / reuse'])
    await encoders.getByRole('checkbox', { name, exact: true }).uncheck()
  await dialog.getByLabel('Lowest resolution').selectOption('2160p')
  expect((await new AxeBuilder({ page }).include('[role="dialog"]').analyze()).violations).toEqual([])
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(dialog).toHaveCount(0)
  const takes = { encoders: ['x265'], min_resolution: '2160p', max_resolution: '' }
  expect(calls.at(-1)).toMatchObject({ path: '/api/nodes/a', body: { takes } })
  await expect(page.getByRole('listitem', { name: 'a', exact: true })).toContainText('Only takes x265, 2160p and up')

  await page.getByRole('button', { name: 'Set up This machine' }).click()
  await expect(dialog.getByLabel('Name')).toHaveCount(0) // the rest of its settings are elsewhere
  await dialog.getByLabel('Highest resolution').selectOption('1080p')
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(dialog).toHaveCount(0)
  expect(calls.at(-1)).toEqual({
    method: 'PATCH',
    path: '/api/nodes/local',
    body: { takes: { encoders: null, min_resolution: '', max_resolution: '1080p' } },
  })
  expect(errors).toEqual([])
})

const GB = 2 ** 30
const PROBLEM = 'a has the rule set mine 0.3.0, and this machine has 0.2.0. Install the same one on both'

test('each machine shows how busy it is, and a rule set that is not the one here', async ({ page }) => {
  const mine = { id: 'mine', version: '0.3.0', problem: PROBLEM }
  const { errors, usage } = await fixture(page, [
    local,
    machine('a', { rule_sets: [mine] }),
    machine('b', { online: false }),
  ])
  usage.local = { cpu: null, ram_used: 8 * GB, ram_total: 32 * GB, temperature: null }
  usage.a = { cpu: 96.6, ram_used: 12.14 * GB, ram_total: 16 * GB, temperature: 71.4 }
  await page.clock.install()
  await settings(page)
  const [here, a, b] = ['This machine', 'a', 'b'].map((name) => page.getByRole('listitem', { name, exact: true }))
  await expect(a.getByRole('meter', { name: 'a CPU' })).toHaveAttribute('value', '96.6')
  await expect(a).toContainText('97%')
  await expect(a).toContainText('12.1 of 16.0 GB')
  await expect(a).toContainText('CPU temperature 71 °C')
  await expect(a).toContainText(PROBLEM)
  await expect(here).toContainText('…')
  await expect(here).not.toContainText('temperature')
  await expect(b.getByRole('meter')).toHaveCount(0)
  // CPU over RAM in every row, however much room it has
  for (const row of [here, a]) {
    const [cpu, ram] = [
      (await row.getByRole('meter').nth(0).boundingBox())!,
      (await row.getByRole('meter').nth(1).boundingBox())!,
    ]
    expect(ram.x).toBe(cpu.x)
    expect(ram.y).toBeGreaterThan(cpu.y)
  }
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([])

  usage.local.cpu = 12
  await page.clock.runFor(3100)
  await expect(here).toContainText('12%')
  await page.getByRole('button', { name: 'Set up a' }).click()
  await expect(page.getByRole('dialog')).toContainText('mine 0.3.0')
  expect(errors).toEqual([])
})

test('on a phone the machines fit the window', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 700 })
  const { errors, usage } = await fixture(page, [
    local,
    machine('a', { problem: 'It runs VideoForge 0.1', online: false }),
  ])
  usage.local = { cpu: 100, ram_used: 100 * GB, ram_total: 128 * GB, temperature: 71 }
  await settings(page)
  await expect(page.getByText('CPU temperature 71 °C')).toBeVisible()
  const list = page.getByRole('region', { name: 'Machines' })
  const { scroll, client } = await list.evaluate((el) => ({ scroll: el.scrollWidth, client: el.clientWidth }))
  expect(scroll).toBeLessThanOrEqual(client)
  await page.getByRole('button', { name: 'Set up a' }).click()
  const box = await page.getByRole('dialog').evaluate((el) => ({ scroll: el.scrollWidth, client: el.clientWidth }))
  expect(box.scroll).toBeLessThanOrEqual(box.client)
  expect(errors).toEqual([])
})

const row = (page: Page, id: string) => page.locator(`[data-job="${id}"]`)

test('queue rows say which machine a job is on, and its transfer', async ({ page }) => {
  const transfer = { direction: 'download' as const, done: 2 ** 30, total: 4 * 2 ** 30, speed: 100 * 2 ** 20 }
  const progress = {
    step: 'Downloading',
    index: 0,
    total: 0,
    fraction: 0.25,
    overall: 0.25,
    reused: false,
    fps: null,
    eta: 30,
    elapsed: 0,
    left: null,
    transfer,
  }
  const { errors, calls } = await fixture(
    page,
    [local, machine('a'), machine('b', { online: false })],
    [
      job('down', { status: 'running', on_node: 'a', progress }),
      job('away', { status: 'running', on_node: 'b', offline: true }),
      job('was', { status: 'done', ran_on: 'a' }),
      job('will', { node: 'a' }),
      job('any'),
    ],
  )
  await page.goto('/#/queue')
  await expect(row(page, 'down')).toContainText('On a')
  await expect(row(page, 'down')).toContainText('1.0 GB of 4.0 GB · 100.0 MB/s · ~0:30 left')
  await expect(row(page, 'down')).toContainText('Downloading')
  const times = row(page, 'down').getByText('100.0 MB/s')
  const cancel = page.getByRole('button', { name: 'Cancel job down.mkv' })
  const [text, button] = [(await times.boundingBox())!, (await cancel.boundingBox())!]
  expect(text.x + text.width).toBeLessThanOrEqual(button.x) // it doesn't run under the button
  await expect(row(page, 'away')).toContainText('b is offline. The job goes on there')
  await expect(row(page, 'was')).toContainText('Ran on a')
  await expect(row(page, 'will')).toContainText('Runs on a')
  await expect(row(page, 'any')).not.toContainText('on ')
  await page.getByRole('button', { name: 'Take back away.mkv' }).click()
  await expect.poll(() => calls.at(-1)?.path).toBe('/api/queue/take-back/away')

  await row(page, 'any').click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Run on…' }).click()
  const dialog = page.getByRole('dialog', { name: 'Run 1 job on' })
  await dialog.getByLabel('Run on').selectOption('b (offline)')
  await dialog.getByRole('button', { name: 'Set' }).click()
  await expect(dialog).toHaveCount(0)
  expect(calls.at(-1)).toMatchObject({ path: '/api/jobs/node', body: { ids: ['any'], node: 'b' } })
  expect(errors).toEqual([])
})

test('with only this machine the queue says nothing of machines', async ({ page }) => {
  const { errors } = await fixture(page, [local], [job('one', { status: 'running' })])
  await page.goto('/#/queue')
  await expect(row(page, 'one')).toBeVisible()
  await expect(row(page, 'one')).not.toContainText('machine')
  await row(page, 'one').click({ button: 'right' })
  await expect(page.getByRole('menuitem', { name: 'Show log' })).toBeVisible()
  await expect(page.getByRole('menuitem', { name: 'Run on…' })).toHaveCount(0)
  expect(errors).toEqual([])
})
