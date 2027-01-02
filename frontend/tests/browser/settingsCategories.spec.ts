import { test, expect, type Page } from '@playwright/test'
import type { ActionSetting, ConfigState, NotificationDestination, RuleSet, Template } from '../../src/lib/types.ts'
import { authStatus } from './authStatus.ts'

// extra: config values a test needs; a PUT /api/config merges into the config and answers with it, as the server does
async function fixture(page: Page, extra: Partial<ConfigState> = {}) {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  const template: Template = {
    video: {
      source_filter: 'ffms2',
      crop: { left: 0, top: 0, right: 0, bottom: 0 },
      resize: null,
      filters: [],
      custom: null,
      pulldown: false,
    },
    encoder: {
      encoder: 'x264',
      rate_control: '2pass',
      crf: 18,
      bitrate_kbps: 8000,
      target_mb: null,
      preset: 'veryslow',
      tune: '',
      depth: 8,
      options: {},
      extra: '',
      source_color: true,
      color_override: false,
      hdr10plus: false,
      dolby_vision: false,
    },
    mux: {
      container: 'mkv',
      extra: '',
      pgs_zlib: false,
      name_template: '',
      template_file_name: false,
      template_title: false,
      name_suffix: '',
    },
    qpf: true,
    crop_mode: 'keep',
    audio: null,
    subs: null,
  }
  const ruleSet: RuleSet = {
    id: 'manual',
    name: 'Manual',
    default: true,
    container: 'mkv',
    containers: [{ id: 'mkv', label: 'MKV (mkvmerge)', extension: '.mkv', tool: 'mkvmerge' }],
    external_subtitles: true,
    track_editor: true,
    track_properties: [],
    defaults: { video: template.video, encoder: template.encoder, template },
  }
  const config: ConfigState = {
    tools: [
      {
        name: 'ffmpeg',
        label: 'ffmpeg',
        purpose: 'Audio and video',
        folder: false,
        path: 'ffmpeg',
        default: 'ffmpeg',
        custom: null,
      },
    ],
    roots: ['D:\\Media'],
    roots_custom: false,
    default_roots: ['D:\\Media'],
    rule_set: 'manual',
    rule_set_default: 'manual',
    rule_sets: [ruleSet],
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
    records_dir: 'D:\\VideoForge\\records',
    data_dir: DATA_DIR,
    notifications: [],
    notification_events: [],
    actions: [],
    action_kinds: [{ id: 'command', label: 'Run command' }],
    action_tokens: {
      job: {
        output_stem: "the output's file name without its extension",
        record: 'the job record (<output>.videoforge.json)',
      },
      queue: {},
    },
    allow_commands: false,
    custom_audio: [],
    custom_audio_problems: {},
    audio_macros: [],
    subs_first: [],
    subs_kinds: false,
    custom_audio_tools: [],
    plugins: { folder: 'plugins', loaded: [], disabled: [], failures: [] },
    ...extra,
  }
  await page.routeWebSocket('**/api/events', () => {})
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/config' && route.request().method() === 'PUT')
      Object.assign(config, route.request().postDataJSON())
    const responses: Record<string, unknown> = {
      '/api/auth/status': authStatus,
      '/api/preset-packs/managed': { presets: [], problems: [] },
      '/api/jobs': [],
      '/api/rule-sets': [ruleSet],
      '/api/nodes': { nodes: [], default: '' },
      '/api/nodes/usage': {},
      '/api/config/cvvdp': { gpu: '', error: 'No GPU', gpus: [] },
      '/api/health': { ok: true, version: 'test' },
      '/api/profiles': { profiles: [{ id: 'default', name: 'Default' }], active: 'default' },
      '/api/presets': {
        video: [],
        encoder: [],
        audio: [],
        template: [{ name: 'Film', data: template }],
        template_defaults: { manual: 'Film' },
        encoder_starters: [],
      },
      '/api/filter-presets': [],
      '/api/config/encoders': [],
      '/api/plugins/updates': [],
      '/api/config/video-options/x264': { dashes: '--', options: [] },
      '/api/settings': { output_dir: '', last_dir: '', output_folders: [], output_default: '' },
      '/api/config': config,
      '/api/config/tools': [],
      '/api/plugins': { folder: 'plugins', items: [], failures: [], management_enabled: true, restart: [] },
      '/api/plugins/catalog': { repositories: [], plugins: [] },
    }
    if (!(path in responses)) throw new Error(`Unexpected settings fixture request: ${path}`)
    await route.fulfill({ json: responses[path] })
  })
  return errors
}

test('Jobs picks the GPU for CVVDP only when there is a choice', async ({ page }) => {
  const errors = await fixture(page)
  let gpus = [{ name: 'RTX', software: false }]
  let picked = ''
  await page.route('**/api/config/cvvdp', (route) => route.fulfill({ json: { gpu: picked || 'RTX', error: '', gpus } }))
  page.on('request', (r) => {
    if (r.method() === 'PUT' && r.url().endsWith('/api/config')) picked = r.postDataJSON().cvvdp_gpu ?? picked
  })
  await page.goto('/#/settings')
  await expect(page.getByText('CVVDP runs on RTX.')).toBeVisible()
  const screen = page.getByLabel('Judge CVVDP on')
  await expect(screen).toHaveValue('monitor')
  const saved = page.waitForRequest((r) => r.method() === 'PUT' && r.url().endsWith('/api/config'))
  await screen.selectOption('tv')
  expect((await saved).postDataJSON()).toMatchObject({ cvvdp_screen: 'tv' })
  const choice = page.getByLabel('Measure CVVDP on')
  await expect(choice).toHaveCount(0)
  gpus = [...gpus, { name: 'llvmpipe', software: true }]
  await page.reload()
  await expect(choice).toHaveValue('')
  await choice.selectOption('llvmpipe')
  await expect(page.getByText('This is the CPU')).toBeVisible()
  expect(errors).toEqual([])
})

const ORDER = [
  'Jobs',
  'Queue & indexing',
  'Presets',
  'Files & folders',
  'Tools',
  'Nodes',
  'Plugins',
  'Automation',
  'Access',
  'Appearance',
  'Profiles',
  'Import & export',
]
// [category, a heading in its pane]
const HOME: [string, string][] = [
  ['Jobs', 'Rule set'],
  ['Jobs', 'Default subtitles'],
  ['Jobs', 'Test encode'],
  ['Jobs', 'Output names'],
  ['Queue & indexing', 'Batch indexing'],
  ['Queue & indexing', 'Audio encodes'],
  ['Queue & indexing', 'Process priority'],
  ['Presets', 'Encoder presets'],
  ['Files & folders', 'Saved output folders'],
  ['Files & folders', 'Work folders'],
  ['Files & folders', 'Folder browser'],
  ['Files & folders', 'Data folder'],
  ['Tools', 'Tools'],
  ['Nodes', 'Machines'],
  ['Plugins', 'Plugins'],
  ['Automation', 'Notifications'],
  ['Automation', 'Actions'],
  ['Appearance', 'Appearance'],
  ['Profiles', 'Profiles'],
  ['Profiles', 'Reset VideoForge'],
  ['Import & export', 'Configuration backup'],
  ['Import & export', 'Preset sharing'],
  ['Import & export', 'Templates and plugins'],
]

const sections = (page: Page) => page.getByRole('navigation', { name: 'Settings sections' })
const open = (page: Page, category: string) =>
  sections(page).getByRole('button', { name: category, exact: true }).click()

test('concurrent job limits survive a settings reload', async ({ page }) => {
  const errors = await fixture(page, {
    concurrency: {
      enabled: false,
      total: 2,
      limit_samples: false,
      encoders: { x264: { cap: 2, run_alone: false }, x265: { cap: 1, run_alone: true } },
    },
  })
  let release!: () => void
  const held = new Promise<void>((resolve) => (release = resolve))
  await page.route('**/api/config', async (route) => {
    if (route.request().method() === 'PUT') await held
    await route.fallback()
  })
  await page.goto('/#/settings')
  await open(page, 'Queue & indexing')
  const saving = page.getByText('Saving…', { exact: true })
  const slots = page.getByLabel('Total job slots')
  try {
    await page.getByLabel('Run multiple full jobs at once').check()
    await expect(saving).toBeVisible()
    await slots.fill('3')
  } finally {
    release()
  }
  await expect(saving).toBeHidden()
  await expect(slots).toHaveValue('3')
  await slots.press('Tab')
  await page.getByRole('group', { name: 'x265' }).getByLabel('Run alone').uncheck()
  const saved = page.waitForResponse(
    (r) =>
      r.url().endsWith('/api/config') &&
      r.request().method() === 'PUT' &&
      r.request().postDataJSON().concurrency.limit_samples,
  )
  await page.getByLabel('Count samples and CRF searches toward job limits').check()
  await saved
  await page.reload()
  await expect(page.getByLabel('Total job slots')).toHaveValue('3')
  await expect(page.getByRole('group', { name: 'x265' }).getByLabel('Run alone')).not.toBeChecked()
  await expect(page.getByLabel('Count samples and CRF searches toward job limits')).toBeChecked()
  expect(errors).toEqual([])
})

test('the global work folder saves and can be cleared', async ({ page }) => {
  const errors = await fixture(page, { work_root: null })
  await page.goto('/#/settings')
  await open(page, 'Files & folders')
  const field = page.getByRole('textbox', { name: 'Global work folder' })
  const saved = (value: string | null) =>
    page.waitForResponse(
      (r) =>
        r.url().endsWith('/api/config') &&
        r.request().method() === 'PUT' &&
        r.request().postDataJSON().work_root === value,
    )
  const path = 'T:\\VideoForge'
  await field.fill(path)
  await Promise.all([saved(path), field.press('Tab')])
  await page.reload()
  await expect(field).toHaveValue(path)
  await Promise.all([saved(null), page.getByRole('button', { name: 'Clear', exact: true }).click()])
  await expect(field).toHaveValue('')
  expect(errors).toEqual([])
})

test('Settings lists twelve categories in order, with the version and Shut down below', async ({ page }) => {
  const errors = await fixture(page)
  await page.goto('/#/settings')
  const nav = sections(page)
  await expect(nav.getByRole('button')).toHaveText([...ORDER, 'Shut down…'])
  await expect(nav).toContainText('VideoForge test')
  await expect(nav.getByRole('button', { name: 'Jobs', exact: true })).toHaveAttribute('aria-current', 'page')
  expect(errors).toEqual([])
})

test('each settings group sits in its category', async ({ page }) => {
  const errors = await fixture(page)
  await page.goto('/#/settings')
  for (const [category, heading] of HOME) {
    await open(page, category)
    await expect(page.getByRole('heading', { name: heading, exact: true }), `${heading} in ${category}`).toBeVisible()
  }
  expect(errors).toEqual([])
})

test('the x265 AVX-512 switch saves with the keyboard and reports unavailable hardware', async ({ page }) => {
  const tool = { name: 'x265', label: 'x265', purpose: 'HEVC video encoder', path: 'x265' }
  const errors = await fixture(page, {
    tools: [{ ...tool, folder: false, default: 'x265', custom: null }],
    x265_avx512: false,
  })
  let supported = true
  await page.route('**/api/config/tools', (route) =>
    route.fulfill({ json: [{ ...tool, found: 'x265', status: 'ok', avx512: supported }] }),
  )
  await page.goto('/#/settings')
  await open(page, 'Tools')
  const toggle = page.getByRole('switch', { name: 'Allow AVX-512' })
  await expect(toggle).toBeEnabled()
  await toggle.focus()
  const saved = page.waitForResponse((r) => r.url().endsWith('/api/config') && r.request().method() === 'PUT')
  await page.keyboard.press('Space')
  expect((await saved).request().postDataJSON()).toEqual({ x265_avx512: true })
  await expect(toggle).toBeChecked()
  await page.reload()
  await expect(toggle).toBeChecked()

  supported = false
  await page.getByRole('button', { name: 'Check again' }).click()
  await expect(page.getByText('AVX-512 is unavailable with this CPU and x265 build.')).toBeVisible()
  await page.getByText('Allow AVX-512', { exact: true }).click()
  await expect(toggle).toBeDisabled()
  await page.setViewportSize(NARROW)
  await page.addStyleTag({ content: WIDE_FONT })
  const settings = page.locator('[class*="@container/settings"]')
  await expect.poll(() => settings.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0)
  expect(errors).toEqual([])
})

for (const [saved, opens] of [
  ['general', 'Jobs'],
  ['encoding', 'Jobs'],
  ['backup', 'Jobs'],
  ['tools', 'Tools'],
]) {
  test(`a remembered "${saved}" category opens ${opens}`, async ({ page }) => {
    const errors = await fixture(page)
    await page.addInitScript((id) => localStorage.setItem('videoforge.settingsTab', id), saved)
    await page.goto('/#/settings')
    await expect(sections(page).getByRole('button', { name: opens, exact: true })).toHaveAttribute(
      'aria-current',
      'page',
    )
    expect(errors).toEqual([])
  })
}

test('Output names: a rule set can name its jobs from the template always, never, or as each template says', async ({
  page,
}) => {
  const errors = await fixture(page)
  const sent: unknown[] = []
  page.on('request', (r) => {
    if (r.method() === 'PUT' && new URL(r.url()).pathname === '/api/config') sent.push(r.postDataJSON())
  })
  await page.goto('/#/settings')
  const fileName = page.getByRole('combobox', { name: 'Manual: File name from the name template' })
  await expect(fileName).toHaveValue('template')
  await expect(fileName.locator('option[value="template"]')).toHaveText('As each template says')
  await expect(fileName).toHaveAccessibleDescription('Manual defaults: off')
  await fileName.selectOption('off')
  await expect.poll(() => sent).toEqual([{ naming: { manual: { file_name: 'off', title: 'template' } } }])
  expect(errors).toEqual([])
})

test('help text under a full-width Settings section is capped to a readable line length', async ({ page }) => {
  const errors = await fixture(page)
  await page.setViewportSize({ width: 1600, height: 900 })
  await page.goto('/#/settings')
  for (const help of [
    page.locator('section[aria-labelledby="output-names"] > p'),
    page.locator('#sample-quality-help'),
  ]) {
    await expect(help).toBeVisible()
    expect((await help.boundingBox())!.width).toBeLessThan(520)
  }
  expect(errors).toEqual([])
})

test('Rule set names the default rule set, not its id', async ({ page }) => {
  const errors = await fixture(page)
  await page.goto('/#/settings')
  await expect(page.getByText('Default: Manual', { exact: true })).toBeVisible()
  expect(errors).toEqual([])
})

// 320 px less a classic 17 px scrollbar, which this Chromium hides; and a wide font, as Linux CI's fonts are wider
const NARROW = { width: 303, height: 700 }
const WIDE_FONT = '*{font-family:Verdana,"DejaVu Sans",sans-serif!important}'

test('Settings fits a 320 px wide window without scrolling sideways', async ({ page }) => {
  await page.setViewportSize(NARROW)
  const errors = await fixture(page)
  await page.goto('/#/settings')
  await page.addStyleTag({ content: WIDE_FONT })
  const settings = page.locator('[class*="@container/settings"]')
  for (const category of ORDER) {
    await open(page, category)
    const { scroll, client } = await settings.evaluate((el) => {
      for (const details of el.querySelectorAll('details')) details.open = true // what's folded away must fit too
      return { scroll: el.scrollWidth, client: el.clientWidth }
    })
    expect.soft(scroll, category).toBeLessThanOrEqual(client)
  }
  expect(errors).toEqual([])
})

test('the menus on Settings › Jobs show their whole choice in a 320 px wide window', async ({ page }) => {
  await page.setViewportSize(NARROW)
  const errors = await fixture(page)
  await page.goto('/#/settings')
  await page.addStyleTag({ content: WIDE_FONT })
  const menus = page.locator('[class*="@container/settings"] select')
  await expect(menus.first()).toBeVisible()
  // a menu can't wrap its choice, so the choice's text, in the menu's font, must fit inside the menu's padding
  const cut = await menus.evaluateAll((selects) =>
    (selects as HTMLSelectElement[]).flatMap((select) => {
      const style = getComputedStyle(select)
      const probe = document.body.appendChild(document.createElement('span'))
      Object.assign(probe.style, { font: style.font, whiteSpace: 'pre', position: 'absolute' })
      probe.textContent = select.selectedOptions[0]?.text ?? ''
      const text = probe.getBoundingClientRect().width
      probe.remove()
      const room = select.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight)
      const name = select.getAttribute('aria-label') ?? select.labels[0]?.innerText.split('\n')[0]
      return text > room ? [`${name}: "${probe.textContent}" needs ${Math.ceil(text)} px, has ${Math.floor(room)}`] : []
    }),
  )
  expect(cut).toEqual([])
  expect(errors).toEqual([])
})

const ABOUT: [string, string][] = [
  [
    'Jobs',
    'The rule set, output names and subtitle rules new jobs start with, how tracks sort, and whether test encodes measure their quality.',
  ],
  [
    'Queue & indexing',
    'When jobs are indexed, how many audio encodes run beside the video, and how encodes share the CPU with other programs.',
  ],
  [
    'Presets',
    'Saved encoder and audio settings you can pick in any job or template, and your own audio encoders. Templates have their own page.',
  ],
  [
    'Files & folders',
    "Saved output folders, work folder location and cleanup, what the folder browser can open, and VideoForge's data folder.",
  ],
  ['Tools', 'The programs VideoForge uses for each step, and where each one is installed.'],
  ['Nodes', 'Run jobs on other computers from this queue, and choose which machine takes a job first.'],
  ['Plugins', 'A plugin can add rule sets, templates and presets, and can run its own code when jobs start or finish.'],
  ['Automation', 'Send notifications and run actions when a job ends or the queue finishes.'],
  ['Appearance', 'How VideoForge looks. Each profile has its own look.'],
  [
    'Profiles',
    'Switch between whole sets of settings, templates and presets, or reset the active one to its defaults.',
  ],
  [
    'Import & export',
    'Back up your settings, templates and presets, move them to another computer, or share presets with others.',
  ],
]

test('each category describes itself in one sentence', async ({ page }) => {
  const errors = await fixture(page)
  await page.goto('/#/settings')
  for (const [category, about] of ABOUT) {
    await open(page, category)
    await expect(page.getByRole('group', { name: category, exact: true })).toHaveAccessibleDescription(about)
  }
  await open(page, 'Presets')
  await page.getByRole('button', { name: 'Open Templates', exact: true }).click()
  await expect(page).toHaveURL(/#\/templates$/)
  expect(errors).toEqual([])
})

// a path with no break opportunities, to show it wraps instead of widening the page
const DATA_DIR = 'D:\\Some\\Very\\Long\\Folder\\Name\\That\\Keeps\\Going\\And\\Going\\VideoForge'

test('Files & folders shows where VideoForge keeps its data, wrapped to the window', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 700 })
  const errors = await fixture(page)
  await page.goto('/#/settings')
  await open(page, 'Files & folders')
  const section = page.getByRole('heading', { name: 'Data folder', exact: true }).locator('..')
  await expect(section).toContainText(DATA_DIR)
  await expect(section).toContainText('VideoForge stores its database, logs, job records and plugins here.')
  const { scroll, client } = await section.evaluate((el) => ({ scroll: el.scrollWidth, client: el.clientWidth }))
  expect(scroll).toBeLessThanOrEqual(client)
  expect(errors).toEqual([])
})

test('Import & export points to template import and plugin install', async ({ page }) => {
  const errors = await fixture(page)
  await page.goto('/#/settings')
  await open(page, 'Import & export')
  await expect(page.getByText('Import and export templates on the Templates page.')).toBeVisible()
  await expect(page.getByText('Install a plugin from its ZIP file under Plugins.')).toBeVisible()
  await page.getByRole('button', { name: 'Open Plugins', exact: true }).click()
  const plugins = sections(page).getByRole('button', { name: 'Plugins', exact: true })
  await expect(plugins).toHaveAttribute('aria-current', 'page')
  await expect(plugins).toBeFocused() // the button that had focus is gone with its tab
  await open(page, 'Import & export')
  await page.getByRole('button', { name: 'Open Templates', exact: true }).click()
  await expect(page).toHaveURL(/#\/templates$/)
  expect(errors).toEqual([])
})

test('in a wide window the list of sections stays in view while a long section scrolls', async ({ page }) => {
  await page.setViewportSize({ width: 1600, height: 700 })
  const errors = await fixture(page, { notifications: ['a', 'b', 'c', 'd', 'e', 'f'].map(notification) })
  await page.goto('/#/settings')
  await open(page, 'Automation')
  const settings = page.locator('[class*="@container/settings"]')
  await expect(page.getByRole('heading', { name: 'Actions', exact: true })).toBeAttached()
  await settings.evaluate((el) => el.scrollTo(0, el.scrollHeight))
  expect(await settings.evaluate((el) => el.scrollTop)).toBeGreaterThan(200)
  await expect(sections(page).getByRole('button', { name: 'Jobs', exact: true })).toBeInViewport({ ratio: 1 })
  await expect(sections(page).getByRole('button', { name: 'Shut down…' })).toBeInViewport({ ratio: 1 })
  expect(errors).toEqual([])
})

test('in a narrow window the remembered section is scrolled into view in the row of sections', async ({ page }) => {
  await page.setViewportSize(NARROW)
  const errors = await fixture(page)
  await page.addInitScript(() => localStorage.setItem('videoforge.settingsTab', 'transfer'))
  await page.goto('/#/settings')
  const remembered = sections(page).getByRole('button', { name: 'Import & export', exact: true })
  await expect(remembered).toHaveAttribute('aria-current', 'page')
  await expect(remembered).toBeInViewport({ ratio: 0.95 }) // the row's edge can clip a fraction of a pixel
  expect(errors).toEqual([])
})

const notification = (name: string): NotificationDestination => ({
  name,
  url: `ntfy://${name}`,
  enabled: true,
  events: [],
})
const action = (name: string): ActionSetting => ({
  name,
  kind: 'command',
  target: 'scan.exe',
  enabled: true,
  events: ['job_done'],
  overwrite: false,
})

test("removing a notification moves focus to the next one's remove button, the one before, then the heading", async ({
  page,
}) => {
  const errors = await fixture(page, {
    notifications: [notification('one'), notification('two'), notification('three')],
  })
  await page.goto('/#/settings')
  await open(page, 'Automation')
  await page.getByRole('button', { name: 'Remove two' }).press('Enter')
  await expect(page.getByRole('button', { name: 'Remove three' })).toBeFocused()
  await page.getByRole('button', { name: 'Remove three' }).press('Enter')
  await expect(page.getByRole('button', { name: 'Remove one' })).toBeFocused()
  await page.getByRole('button', { name: 'Remove one' }).press('Enter')
  await expect(page.getByRole('heading', { name: 'Notifications', exact: true })).toBeFocused()
  expect(errors).toEqual([])
})

test('removing a folder browser root or an action keeps keyboard focus in its list', async ({ page }) => {
  const errors = await fixture(page, {
    roots: ['D:\\A', 'D:\\B'],
    roots_custom: true,
    actions: [action('first'), action('second')],
  })
  await page.goto('/#/settings')
  await open(page, 'Files & folders')
  await page.getByRole('button', { name: 'Remove D:\\A' }).press('Enter')
  await expect(page.getByRole('button', { name: 'Remove D:\\B' })).toBeFocused()
  await open(page, 'Automation')
  await page.getByRole('button', { name: 'Remove second' }).press('Enter')
  await expect(page.getByRole('button', { name: 'Remove first' })).toBeFocused()
  await page.getByRole('button', { name: 'Remove first' }).press('Enter')
  await expect(page.getByRole('heading', { name: 'Actions', exact: true })).toBeFocused()
  expect(errors).toEqual([])
})

test('a page change moves keyboard focus to the new page; a side menu click keeps it on the menu', async ({ page }) => {
  const errors = await fixture(page)
  await page.goto('/#/settings')
  await open(page, 'Presets')
  await page.getByRole('button', { name: 'Open Templates', exact: true }).press('Enter')
  await expect(page.getByRole('heading', { name: 'Templates', level: 1 })).toBeFocused()
  await page.evaluate(() => (location.hash = '#/queue')) // as the browser's Back would: the Queue has no heading
  await expect(page.locator('main')).toBeFocused()
  const menu = page.getByRole('navigation', { name: 'Main navigation' })
  await menu.getByRole('button', { name: 'Log', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Log', level: 1 })).toBeVisible()
  await expect(menu.getByRole('button', { name: 'Log', exact: true })).toBeFocused()
  expect(errors).toEqual([])
})

test('Shut down asks first and says how to start again', async ({ page }) => {
  const errors = await fixture(page)
  await page.goto('/#/settings')
  await sections(page).getByRole('button', { name: 'Shut down…' }).click()
  await expect(page.getByRole('dialog')).toContainText('Start VideoForge again with videoforge serve')
  expect(errors).toEqual([])
})
