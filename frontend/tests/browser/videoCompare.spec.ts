import { test, expect, type Page, type WebSocketRoute } from '@playwright/test'
import type { JobDetail, JobSummary } from '../../src/lib/types.ts'

// The Video tab's preview: the compare (always offered, with what each needs), the filters' before and after,
// the split view, bookmarks, and going to a time. Frames are SVGs, one colour per stage, so each side is known.
const FRAMES = 240
const COLOURS: Record<string, string> = { crop: '#204060', output: '#204060', unfiltered: '#a03020' }

// Set by a test that looks at the page during a save: the save's answer waits for it.
let saveHeld: Promise<void> | null = null
test.beforeEach(() => {
  saveHeld = null
})

async function fixture(
  page: Page,
  extraFilters: JobDetail['spec']['video']['filters'] = [],
  status: JobSummary['status'] = 'ready',
) {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  const frames: string[] = [] // each frame request's stage:n
  const job: JobSummary = {
    id: 'job-0',
    name: 'Show S01E01',
    label: '',
    group: null,
    group_name: '',
    source: 'D:\\Media\\Show.S01E01.mkv',
    rule_set: 'manual',
    status,
    progress: null,
    issue: '',
    issue_counts: { block: 0, warn: 0 },
    output: null,
    encoder: 'x265',
    crop: null,
    custom_script: false,
    pause_after_pass1: false,
    indexed: true,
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
  }
  const detail: JobDetail = {
    ...job,
    issues: [],
    steps: {},
    made: null,
    plan: null,
    tracks: null,
    output_name: null,
    output_title: null,
    color_args: null,
    target: null,
    sample: null,
    search: null,
    compare: { encode: false, sample: false, filters: true },
    spec: {
      id: job.id,
      rule_set: 'manual',
      inputs: { source: job.source, encode: null, subtitles: [], chapters: null, encode_state: '', audio: [] },
      video: {
        source_filter: 'ffms2',
        crop: { left: 0, top: 0, right: 0, bottom: 0 },
        resize: null,
        filters: [
          { category: 'crop', name: 'Crop', script: '', enabled: true },
          { category: 'deband', name: 'Deband', script: 'clip = deband(clip)', enabled: true },
          ...extraFilters,
          { category: 'resize', name: 'Resize', script: '', enabled: true },
        ],
        custom: null,
        pulldown: false,
      },
      encoder: {
        encoder: 'x265',
        rate_control: 'crf',
        crf: 18,
        bitrate_kbps: 0,
        target_mb: null,
        preset: 'medium',
        tune: '',
        depth: 10,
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
      overrides: { original_language: null, audio_track_ids: null, tracks: {}, order: null, copies: [] },
      qpf: false,
      output_dir: null,
      output_policy: 'stop',
      autocrop: false,
      audio_template: null,
      subs_template: null,
      audio_from_template: null,
      subs_from_template: null,
      output_name: '',
      label: '',
    },
  }
  let socket: WebSocketRoute | undefined
  await page.routeWebSocket('**/api/events', (ws) => {
    socket = ws
  })
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url())
    const path = url.pathname
    const stage = url.searchParams.get('stage') ?? 'output'
    if (path.endsWith('/video/frame')) {
      frames.push(`${stage}:${url.searchParams.get('n')}`)
      // The crop stage's top row is black: a dirty border line for the edge readout.
      const dirty = stage === 'crop' ? '<rect width="64" height="1" fill="#000"/>' : ''
      const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="64" height="36"><rect width="64" height="36" fill="${COLOURS[stage]}"/>${dirty}</svg>`
      const headers: Record<string, string> = { 'X-Frame-Type': 'I' }
      if (stage === 'crop') headers['X-Crop-View'] = '1' // the margins are on: the crop lines are drawn
      return route.fulfill({ body: svg, contentType: 'image/svg+xml', headers })
    }
    if (route.request().method() !== 'GET' && path === '/api/jobs/job-0') {
      // A save: the job as changed, a moment later (long enough to see what shows meanwhile).
      detail.spec = { ...detail.spec, ...route.request().postDataJSON() }
      await (saveHeld ?? new Promise((r) => setTimeout(r, 300)))
      return route.fulfill({ json: detail })
    }
    let json: unknown
    if (path === '/api/jobs') json = [job]
    else if (path === '/api/health') json = { ok: true, version: 'test' }
    else if (path === '/api/profiles') json = { profiles: [{ id: 'default', name: 'Default' }], active: 'default' }
    else if (path === '/api/presets')
      json = { video: [], encoder: [], audio: [], template: [], template_defaults: {}, encoder_starters: [] }
    else if (path === '/api/jobs/job-0') json = detail
    else if (path === '/api/jobs/job-0/log-snapshot') json = { seq: 0, steps: [], lines: [] }
    else if (path === '/api/jobs/job-0/video/info')
      json = { frames: FRAMES, width: 64, height: 36, fps_num: 24, fps_den: 1, format: 'YUV420P10', bits: 10, fps: 24 }
    else if (path === '/api/config/video-options/x265') json = { dashes: '--', options: [] }
    else if (['/api/rule-sets', '/api/config/encoders', '/api/filter-presets'].includes(path)) json = []
    else return route.fulfill({ status: 404, json: { detail: `not mocked: ${path}` } })
    await route.fulfill({ json })
  })
  await page.goto('/#/queue')
  await page.locator('[data-job="job-0"]').click()
  await expect(page.getByRole('tab', { name: 'Video', exact: true })).toHaveAttribute('aria-selected', 'true')
  const setStatus = (to: JobSummary['status']) => {
    job.status = detail.status = to
    socket!.send(JSON.stringify({ type: 'job', id: job.id }))
  }
  return { errors, frames, setStatus }
}

test('compare is always offered, saying what each choice needs', async ({ page }) => {
  const { errors } = await fixture(page)
  const compare = page.getByRole('combobox', { name: 'Compare', exact: true })
  await expect(compare).toBeVisible()
  await expect(compare.locator('option[value="filters"]')).toBeEnabled()
  await expect(compare.locator('option[value="sample"]')).toBeDisabled()
  await expect(compare.locator('option[value="sample"]')).toHaveText(
    'Compare: test encode (run one on the Encoder tab)',
  )
  await expect(compare.locator('option[value="encode"]')).toBeDisabled()
  expect(errors).toEqual([])
})

test("the filters' compare flips and splits the frame before and after them", async ({ page }) => {
  const { errors, frames } = await fixture(page)
  await page.getByRole('combobox', { name: 'Compare', exact: true }).selectOption('filters')
  await expect(page.getByText('After filters · C flips')).toBeVisible()
  await expect.poll(() => frames.includes('unfiltered:0') && frames.includes('output:0')).toBe(true)

  // Flips show the kept frames: each side was loaded once.
  await page.getByRole('radio', { name: 'Before', exact: true }).click()
  await page.getByRole('radio', { name: 'After', exact: true }).click()
  await page.getByRole('radio', { name: 'Before', exact: true }).click()
  await expect(page.getByText('Before filters · C flips')).toBeVisible()
  expect(frames.filter((f) => f === 'unfiltered:0' || f === 'output:0').sort()).toEqual(['output:0', 'unfiltered:0'])

  // Split: the picked side left of the line, the other right of it, both at this frame.
  await page.getByRole('button', { name: 'Split', exact: true }).click()
  await expect(page.getByText('Left: Before filters · Right: After filters · C swaps')).toBeVisible()
  await expect(page.getByRole('application').locator('[data-compare-notice]')).toHaveCount(0) // by the buttons, off the frame
  const line = page.getByRole('slider', { name: 'Split line', exact: true })
  await expect(line).toHaveAttribute('aria-valuenow', '50')
  await expect(page.getByRole('img', { name: 'The other side of frame 0' })).toBeVisible()
  await line.focus()
  await page.keyboard.press('Shift+ArrowLeft')
  await expect(line).toHaveAttribute('aria-valuenow', '40')
  const box = (await page.getByRole('img', { name: 'Frame 0', exact: true }).boundingBox())!
  await line.hover()
  await page.mouse.down()
  await page.mouse.move(box.x + box.width * 0.75, box.y + box.height / 2)
  await page.mouse.up()
  await expect(line).toHaveAttribute('aria-valuenow', '75')
  expect(errors).toEqual([])
})

test("Edges shows the four crop edges at once, at a close zoom; the wheel moves a panel's line, E goes back", async ({
  page,
}) => {
  const { errors } = await fixture(page)
  const edges = page.getByRole('button', { name: 'Edges', exact: true })
  await edges.click()
  await expect(edges).toHaveAttribute('aria-pressed', 'true')
  const view = page.locator('[data-edges]')
  // It expands the editor for room, and turning it off restores it.
  await expect(page.getByRole('button', { name: 'Restore', exact: true })).toBeVisible()
  for (const side of ['Top', 'Left', 'Right', 'Bottom'])
    await expect(view.getByRole('group', { name: `${side} edge`, exact: true })).toBeVisible()
  // On at Fit, it opens at a close look; zooming out stops at 100%, and Fit can't be picked.
  const zoom = page.getByRole('combobox', { name: 'Zoom', exact: true })
  await expect(zoom).not.toHaveValue('0')
  for (let i = 0; i < 12; i++) await page.getByRole('button', { name: 'Zoom out', exact: true }).click()
  await expect(zoom).toHaveValue('100')
  await expect(zoom.locator('option[value="0"]')).toBeDisabled()
  await expect(zoom.locator('option[value="50"]')).toBeDisabled()

  // The middle shows the whole frame with a box where each panel looks.
  await expect(view.locator('[data-edge-map]')).toBeVisible()
  await expect(view.locator('[data-seen]')).toHaveCount(4)
  // Ctrl+wheel over the middle zooms the panels (not the page).
  await view.locator('[data-edge-map]').hover()
  await page.keyboard.down('Control')
  await page.mouse.wheel(0, -100)
  await page.keyboard.up('Control')
  await expect(zoom).toHaveValue('150')

  // The wheel on the top panel crops the top: 2 px a notch.
  const top = view.getByRole('group', { name: 'Top edge', exact: true })
  await top.hover()
  await page.mouse.wheel(0, 100)
  await expect(top.locator('[data-edge-label]')).toHaveText('Top 2')
  await expect(view.locator('[data-edge-label="bottom"]')).toHaveText('Bottom 0')
  // Its box on the map stands out while the pointer is on it; the label's × puts the side back to 0.
  await expect(view.locator('[data-seen="top"]')).toHaveAttribute('data-hover', 'true')
  await expect(view.getByRole('button', { name: 'Reset the bottom crop to 0' })).toHaveCount(0)
  await top.getByRole('button', { name: 'Reset the top crop to 0' }).click()
  await expect(top.locator('[data-edge-label]')).toHaveText('Top 0')
  await expect(top.getByRole('button', { name: 'Reset the top crop to 0' })).toHaveCount(0)
  // − and + on a chip nudge its side 2 px; − is off at 0.
  const right = view.getByRole('group', { name: 'Right edge', exact: true })
  await expect(right.getByRole('button', { name: 'Crop 2 px less from the right' })).toBeDisabled()
  await right.getByRole('button', { name: 'Crop 2 px more from the right' }).click()
  await expect(right.locator('[data-edge-label]')).toHaveText('Right 2')
  await right.getByRole('button', { name: 'Crop 2 px less from the right' }).click()
  await expect(right.locator('[data-edge-label]')).toHaveText('Right 0')

  // E (with the view focused) goes back to the whole frame.
  await view.focus()
  await page.keyboard.press('e')
  await expect(view).toHaveCount(0)
  await expect(edges).toHaveAttribute('aria-pressed', 'false')
  await expect(page.getByRole('button', { name: 'Expand', exact: true })).toBeVisible()
  // Expanded beforehand, it stays expanded when the edges go.
  await page.getByRole('button', { name: 'Expand', exact: true }).click()
  await edges.click()
  await edges.click()
  await expect(page.getByRole('button', { name: 'Restore', exact: true })).toBeVisible()
  await expect(page.getByRole('img', { name: 'Frame 0', exact: true })).toBeVisible()
  expect(errors).toEqual([])
})

test('a dragged crop line saves once, when it is let go, however slow the drag', async ({ page }) => {
  const { errors } = await fixture(page)
  const saves: string[] = []
  page.on('request', (r) => r.method() !== 'GET' && r.url().includes('/api/jobs/job-0') && saves.push(r.url()))
  await page.getByRole('button', { name: 'Edges', exact: true }).click()
  const top = page.locator('[data-edge="top"]')
  const box = (await top.boundingBox())!
  // The frame's edge sits 24 px in from the panel's outer side: with nothing cropped, so does the line.
  const x = box.x + box.width / 2
  await page.mouse.move(x, box.y + 24)
  await page.mouse.down()
  for (let i = 1; i <= 3; i++) {
    await page.mouse.move(x, box.y + 24 + i * 4)
    await page.waitForTimeout(450) // past the editor's save delay
  }
  expect(saves).toEqual([])
  await expect(top.locator('[data-edge-label]')).not.toHaveText('Top 0')
  await page.mouse.up()
  await expect.poll(() => saves.length).toBe(1)
  expect(errors).toEqual([])
})

test("a crop change saves without moving the page: the edges keep their size while it's saved", async ({ page }) => {
  const { errors } = await fixture(page)
  await page.getByRole('button', { name: 'Edges', exact: true }).click()
  const view = page.locator('[data-edges]')
  await expect(view).toBeVisible()
  // The view's height on every frame drawn from the click on.
  await page.evaluate(() => {
    const w = window as unknown as { heights: number[] }
    w.heights = []
    const tick = () => {
      const el = document.querySelector('[data-edges]')
      w.heights.push(el ? Math.round(el.getBoundingClientRect().height) : -1)
      requestAnimationFrame(tick)
    }
    tick()
  })
  let release = () => {}
  saveHeld = new Promise((r) => (release = r))
  await page.getByRole('button', { name: 'Crop 2 px more from the left' }).click()
  await expect(page.getByRole('status', { name: 'Saving the change' })).toBeVisible()
  release()
  await expect(page.getByRole('status', { name: 'Saving the change' })).toHaveCount(0)
  const heights = await page.evaluate(() => (window as unknown as { heights: number[] }).heights)
  expect(new Set(heights).size).toBe(1)
  expect(errors).toEqual([])
})

test("each edge panel reads its first kept lines' brightness and flags a dirty one", async ({ page }) => {
  const { errors } = await fixture(page)
  await page.getByRole('button', { name: 'Edges', exact: true }).click()
  const top = page.locator('[data-edge-read="top"]')
  // #204060 is luma 60; the black first row is 0, and off the steady level.
  await expect(top.locator('[data-v]')).toHaveText(['0', '60', '60', '60', '60'])
  await expect(top.locator('[data-off]')).toHaveText('0')
  await expect(page.locator('[data-edge-read="bottom"] [data-v]')).toHaveText(['60', '60', '60', '60', '60'])
  await expect(page.locator('[data-edge-read="bottom"] [data-off]')).toHaveCount(0)
  // Cropped off, the black row leaves the readout: it starts at the first kept row.
  await page.getByRole('button', { name: 'Crop 2 px more from the top' }).click()
  await expect(top.locator('[data-v]')).toHaveText(['60', '60', '60', '60', '60'])
  await expect(top.locator('[data-off]')).toHaveCount(0)
  // Each chip stays inside its panel, the narrow side ones too.
  for (const side of ['top', 'left', 'right', 'bottom']) {
    const panel = (await page.locator(`[data-edge="${side}"]`).boundingBox())!
    const chip = (await page
      .getByRole('group', { name: `${side[0].toUpperCase()}${side.slice(1)} crop` })
      .boundingBox())!
    expect(chip.x).toBeGreaterThanOrEqual(panel.x)
    expect(chip.x + chip.width).toBeLessThanOrEqual(panel.x + panel.width + 0.5)
  }
  expect(errors).toEqual([])
})

test('bookmarks mark frames on the scrub bar, and [ and ] go between them; a time goes to its frame', async ({
  page,
}) => {
  const { errors } = await fixture(page)
  const viewport = page.getByRole('application')
  const box = page.getByRole('textbox', { name: 'Frame number or time', exact: true })
  await viewport.focus()
  await page.keyboard.press('m')
  await expect(page.locator('[data-mark="0"]')).toHaveCount(1)
  await expect(page.getByRole('button', { name: 'Bookmark this frame' })).toHaveAttribute('aria-pressed', 'true')
  // the tick is the accent, edged so it shows on the filled track; the pressed button is never the accent
  await expect(page.locator('[data-mark="0"]')).toHaveClass(/(^|\s)bg-primary(\s|$)/)
  await expect(page.locator('[data-mark="0"]')).toHaveClass(/(^|\s)ring-background(\s|$)/)
  const icon = page.getByRole('button', { name: 'Bookmark this frame' }).locator('svg')
  await expect(icon).toHaveClass(/(^|\s)fill-current(\s|$)/)
  await expect(icon).not.toHaveClass(/primary/)

  await box.fill('0:05')
  await box.press('Enter')
  await expect(box).toHaveValue('120')
  await page.getByRole('button', { name: 'Bookmark this frame' }).click()
  await expect(page.locator('[data-mark]')).toHaveCount(2)

  await viewport.focus()
  await page.keyboard.press('Home')
  await page.keyboard.press(']')
  await expect(box).toHaveValue('120')
  await page.keyboard.press('[')
  await expect(box).toHaveValue('0')

  // Kept in this browser: a reload brings them back.
  await page.reload()
  await page.locator('[data-job="job-0"]').click()
  await expect(page.locator('[data-mark]')).toHaveCount(2)
  expect(errors).toEqual([])
})

test("a preview error above the frame shows in full: a missing plugin's line, then the raw error", async ({ page }) => {
  const { errors } = await fixture(page)
  const hint =
    "VapourSynth can't find the FFMS2 plugin, which the Source filter needs. Install it, or choose another Source filter."
  const raw =
    'Line 3: AttributeError: No attribute with the name ffms2 exists. Did you mistype a plugin namespace or forget to install a plugin?'
  await page.route('**/api/jobs/job-0/video/info**', (route) =>
    route.fulfill({ status: 422, json: { detail: `${hint}\n\n${raw}` } }),
  )
  await page.reload()
  const line = page.getByText(hint)
  await expect(line).toBeVisible()
  expect(await line.evaluate((el) => el.textContent)).toBe(`${hint}\n\n${raw}`) // the raw error a line under it
  expect(await line.evaluate((el) => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight)).toBe(true) // nothing cut off
  expect(errors).toEqual([])
})

test('the preview and the script check show their figures in the code font', async ({ page }) => {
  const { errors } = await fixture(page)
  // The script and a passing check, so the Video tab shows the check's grid of figures.
  const script = { script: 'video.vpy', head: ['clip = src'], body: [], tail: ['clip.set_output()'], custom: false }
  const info = { frames: 240, width: 64, height: 36, fps_num: 24, fps_den: 1, format: 'YUV420P10', bits: 10, fps: 24 }
  await page.route('**/api/jobs/job-0/video/script', (route) => route.fulfill({ json: script }))
  await page.route('**/api/jobs/job-0/video/check', (route) => route.fulfill({ json: { ok: true, info } }))
  await page.reload()
  const mono = /^"?Cascadia Mono/
  const sizeLine = page.getByText(/^64×36 → 64×36 · \d+%/)
  await expect(sizeLine).toHaveCSS('font-family', mono) // the frame's size and zoom
  // The wider code font still fits the preview's toolbar at 1280 px.
  await page.setViewportSize({ width: 1280, height: 800 })
  const fits = await sizeLine.evaluate((el) => {
    const bar = el.parentElement!
    return (
      el.getBoundingClientRect().right <= bar.getBoundingClientRect().right + 1 && bar.scrollWidth <= bar.clientWidth
    )
  })
  expect(fits).toBe(true)
  await expect(page.getByText(/^\/ \d+ · /)).toHaveCSS('font-family', mono) // the frame count and time
  // The frame controls fit their row at every width the layout gives them (352 px at 1440, 512 at 1600),
  // and squeezed by the splitter, where previous, the slider and next share the first line above the rest.
  const controls = page
    .getByRole('textbox', { name: 'Frame number or time', exact: true })
    .locator('xpath=ancestor::div[contains(@class, "@container")][1]/div')
  for (const width of [1280, 1440, 1600, 1920]) {
    await page.setViewportSize({ width, height: 800 })
    await expect.poll(() => controls.evaluate((row) => row.scrollWidth <= row.clientWidth)).toBe(true)
  }
  for (const width of ['220px', '300px', '400px']) {
    await controls.evaluate((row, w) => (row.parentElement!.style.width = w), width)
    await expect
      .poll(() =>
        controls.evaluate((row) => {
          const box = (sel: string) => row.querySelector(sel)!.getBoundingClientRect()
          const slider = box('input[type=range]')
          const mid = (r: DOMRect) => r.top + r.height / 2
          const [prev, next, field] = [
            box('[aria-label="Previous frame"]'),
            box('[aria-label="Next frame"]'),
            box('[aria-label="Frame number or time"]'),
          ]
          return (
            row.scrollWidth <= row.clientWidth &&
            prev.right <= slider.left &&
            slider.right <= next.left &&
            Math.abs(mid(prev) - mid(slider)) < 2 &&
            Math.abs(mid(next) - mid(slider)) < 2 &&
            slider.bottom <= field.top
          )
        }),
      )
      .toBe(true)
  }
  await controls.evaluate((row) => (row.parentElement!.style.width = ''))
  await page.setViewportSize({ width: 1280, height: 800 })
  // The script check (on the Script side tab): its values are figures, its labels stay in the normal font.
  await page.getByRole('tab', { name: 'Script', exact: true }).click()
  const label = page.getByText('Size', { exact: true })
  const size = label.locator('xpath=..') // the label's row: "Size 64×36"
  await expect(size).toContainText('64×36')
  await expect(size.locator('.readout')).toHaveText('64×36')
  await expect(size.locator('.readout')).toHaveCSS('font-family', mono)
  await expect(label).not.toHaveCSS('font-family', mono)
  expect(errors).toEqual([])
})

test("an edge filter's sides are boxes that write its lines; its row reads out the sides set", async ({ page }) => {
  const { errors } = await fixture(page, [
    {
      category: 'restoration',
      name: 'FillBorders',
      script: "clip = core.fb.FillBorders(clip, left=2, top=0, right=2, bottom=0, mode='fillmargins')",
      enabled: true,
    },
  ])
  const row = page.getByRole('button', { name: /^FillBorders/ })
  await expect(row).toContainText('L2 R2')
  await expect(page.getByRole('button', { name: /^Deband/ })).toContainText('Deband') // no sides: its category
  await expect(row).toHaveAttribute('aria-expanded', 'false')
  await row.click()
  await expect(row).toHaveAttribute('aria-expanded', 'true')
  const top = page.getByRole('listitem').filter({ has: row }).getByLabel('top', { exact: true })
  await expect(top).toHaveValue('0')
  await top.fill('1')
  await top.press('Tab')
  await expect(page.getByLabel('FillBorders lines')).toHaveValue(/left=2, top=1, right=2, bottom=0/)
  await expect(row).toContainText('L2 T1 R2')
  await page
    .locator('section', { has: page.getByText('Filters', { exact: true }) })
    .last()
    .screenshot({
      path: '../build/queue-browser-results/filter-chain.png',
    })
  expect(errors).toEqual([])
})

test("rektlvls' lines are boxes that write its lists; its row reads out the lines changed", async ({ page }) => {
  const { errors } = await fixture(page, [
    {
      category: 'restoration',
      name: 'rektlvls',
      script: 'import rekt\nclip = rekt.rektlvls(clip, rownum=[0, -1], rowval=[0, 0], colnum=[0, -1], colval=[0, 0])',
      enabled: true,
    },
  ])
  const row = page.getByRole('button', { name: /^rektlvls/ })
  await expect(row).toContainText('none')
  await row.click()
  const item = page.getByRole('listitem').filter({ has: row })
  const lines = page.getByLabel('rektlvls lines', { exact: true })
  await item.getByLabel('Line 2 adjust').fill('-4')
  await item.getByLabel('Line 2 adjust').press('Tab')
  await expect(lines).toHaveValue(/rownum=\[0, -1\], rowval=\[0, -4\]/)
  await expect(row).toContainText('B1-4')
  await item.getByLabel('Line 4 side').selectOption('top')
  await expect(lines).toHaveValue(/rownum=\[0, -1, 0\], rowval=\[0, -4, 0\], colnum=\[0\], colval=\[0\]/)
  await item.getByRole('button', { name: 'Remove line 1' }).click()
  await item.getByRole('button', { name: 'Line', exact: true }).click() // the next line in from the last one's side (left)
  await expect(lines).toHaveValue(/rownum=\[-1, 0\], rowval=\[-4, 0\], colnum=\[0, 1\], colval=\[0, 0\]/)
  await page
    .locator('section', { has: page.getByText('Filters', { exact: true }) })
    .last()
    .screenshot({ path: '../build/queue-browser-results/filter-chain-rektlvls.png' })
  expect(errors).toEqual([])
})

test("a filter row's move and remove buttons show on the row pointed at, tabbed into or open", async ({ page }) => {
  const { errors } = await fixture(page)
  const item = page.getByRole('listitem').filter({ has: page.getByRole('button', { name: /^Deband/ }) })
  const remove = item.getByRole('button', { name: 'Remove Deband' })
  const shown = () => remove.evaluate((el) => getComputedStyle(el.parentElement!).opacity)
  await expect.poll(shown).toBe('0')
  await item.hover()
  await expect.poll(shown).toBe('1')
  await page.mouse.move(0, 0)
  await expect.poll(shown).toBe('0')
  await item.getByRole('checkbox').focus() // tabbing in
  await expect.poll(shown).toBe('1')
  await item.getByRole('button', { name: /^Deband/ }).click()
  await page.mouse.move(0, 0)
  await page.locator('body').click({ position: { x: 0, y: 0 } })
  await expect.poll(shown).toBe('1') // open
  await page
    .locator('section', { has: page.getByText('Filters', { exact: true }) })
    .last()
    .screenshot({
      path: '../build/queue-browser-results/filter-chain-quiet.png',
    })
  expect(errors).toEqual([])
})

const FILL = {
  category: 'restoration' as const,
  name: 'FillBorders',
  script: "clip = core.fb.FillBorders(clip, left=2, top=0, right=2, bottom=0, mode='fillmargins')",
  enabled: true,
}
const order = (page: Page) =>
  page.locator('li[data-step]').evaluateAll((rows) => rows.map((r) => r.getAttribute('data-step')))

test('a step dragged by its grip drops in the gap the line shows; the open step stays open as it moves', async ({
  page,
}) => {
  const { errors } = await fixture(page, [FILL])
  await expect.poll(() => order(page)).toEqual(['Crop', 'Deband', 'FillBorders', 'Resize'])
  await page.getByRole('button', { name: /^Deband/ }).click() // open
  const grip = page.locator('li[data-step="Deband"] [data-grip]')
  const resize = (await page.locator('li[data-step="Resize"]').boundingBox())!
  await grip.hover()
  await page.mouse.down()
  await page.mouse.move(resize.x + 40, resize.y + 2, { steps: 5 }) // upper half of Resize: the gap above it
  await expect(page.locator('li[data-step="Resize"]')).toHaveClass(/inset_0_2px/)
  await page
    .locator('section', { has: page.getByText('Filters', { exact: true }) })
    .last()
    .screenshot({
      path: '../build/queue-browser-results/filter-chain-drag.png',
    })
  await page.mouse.up()
  await expect.poll(() => order(page)).toEqual(['Crop', 'FillBorders', 'Deband', 'Resize'])
  await expect(page.getByRole('button', { name: /^Deband/ })).toHaveAttribute('aria-expanded', 'true')
  await expect(page.getByRole('button', { name: /^FillBorders/ })).toHaveAttribute('aria-expanded', 'false')

  // Escape mid-drag leaves the chain as it was; the arrows move the open step too.
  await page.locator('li[data-step="Deband"] [data-grip]').hover()
  await page.mouse.down()
  await page.mouse.move(resize.x + 40, 0, { steps: 5 })
  await page.keyboard.press('Escape')
  await page.mouse.up()
  await expect.poll(() => order(page)).toEqual(['Crop', 'FillBorders', 'Deband', 'Resize'])
  await page.getByRole('button', { name: 'Move Deband up' }).click()
  await expect.poll(() => order(page)).toEqual(['Crop', 'Deband', 'FillBorders', 'Resize'])
  await expect(page.getByRole('button', { name: /^Deband/ })).toHaveAttribute('aria-expanded', 'true')
  expect(errors).toEqual([])
})

test('the Crop and Resize steps go to their sections', async ({ page }) => {
  const { errors } = await fixture(page)
  await page.locator('li[data-step="Crop"]').getByRole('button', { name: /^Crop/ }).click()
  await expect(page.locator('[data-filter-section="crop"] input').first()).toBeFocused()
  await page
    .locator('li[data-step="Resize"]')
    .getByRole('button', { name: /^Resize/ })
    .click()
  await expect(page.locator('[data-filter-section="resize"] button').first()).toBeFocused()
  expect(errors).toEqual([])
})

for (const status of ['queued', 'running', 'done'] as const)
  test(`a ${status} job's preview opens only on Show preview, and stays open for it`, async ({ page }) => {
    const { errors, frames } = await fixture(page, [], status)
    const show = page.getByRole('button', { name: 'Show preview', exact: true })
    await expect(show).toBeVisible()
    await page.getByRole('tab', { name: 'Encoder', exact: true }).click()
    await page.getByRole('tab', { name: 'Video', exact: true }).click()
    await expect(show).toBeVisible()
    expect(frames).toEqual([])

    await show.click()
    await expect(page.getByRole('img', { name: 'Frame 0', exact: true })).toBeVisible()
    await page.getByRole('tab', { name: 'Encoder', exact: true }).click()
    await page.getByRole('tab', { name: 'Video', exact: true }).click()
    await expect(page.getByRole('img', { name: 'Frame 0', exact: true })).toBeVisible()
    expect(errors).toEqual([])
  })

test('queueing a job keeps the preview on screen, and it waits for a click the next time', async ({ page }) => {
  const { errors, setStatus } = await fixture(page)
  const frame = page.getByRole('img', { name: 'Frame 0', exact: true })
  await expect(frame).toBeVisible()
  setStatus('queued')
  await expect(page.locator('[data-job="job-0"]')).toContainText('Queued')
  await expect(frame).toBeVisible()

  await page.getByRole('tab', { name: 'Encoder', exact: true }).click()
  await page.getByRole('tab', { name: 'Video', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Show preview', exact: true })).toBeVisible()
  setStatus('ready') // unqueued: it's being set up again
  await expect(frame).toBeVisible()
  expect(errors).toEqual([])
})

test('the resize takes extra arguments, and saves only ones it can use', async ({ page }) => {
  const { errors } = await fixture(page)
  const saved: (string | undefined)[] = []
  page.on('request', (r) => {
    if (r.method() !== 'GET' && r.url().endsWith('/api/jobs/job-0')) saved.push(r.postDataJSON().video?.resize?.args)
  })
  const section = page.locator('[data-filter-section="resize"]')
  await section.getByRole('checkbox', { name: 'Resize', exact: true }).click()
  const args = section.getByRole('textbox', { name: 'Extra arguments', exact: true })
  await args.fill('width=2')
  await args.press('Enter')
  await expect(section.getByText('width is already in the call. Not saved yet.')).toBeVisible()
  await expect(args).toHaveAttribute('aria-invalid', 'true')
  await args.fill('src_top=1, src_height=1606')
  await expect(args).toHaveAttribute('aria-invalid', 'false')
  await args.press('Enter')
  await expect.poll(() => saved.at(-1)).toBe('src_top=1, src_height=1606')
  await expect(args).toHaveValue('src_top=1, src_height=1606')
  expect(saved).not.toContain('width=2')
  if (process.env.RESIZE_SHOT) await section.screenshot({ path: process.env.RESIZE_SHOT })
  expect(errors).toEqual([])
})
