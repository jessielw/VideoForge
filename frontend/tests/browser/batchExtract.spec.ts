import { test, expect, type WebSocketRoute } from '@playwright/test'
import type { ExtractItem, ExtractOptions, ExtractSource, ExtractState } from '../../src/lib/types.ts'
import { authStatus } from './authStatus.ts'

function track(
  id: number,
  kind: ExtractItem['kind'],
  format: string,
  language: string,
  extra: Partial<ExtractItem> = {},
) {
  const sub = kind === 'subtitles'
  return {
    key: `track:${id}`,
    kind,
    id,
    number: id + 1,
    codec: sub ? 'S_TEXT/ASS' : 'A_FLAC',
    format,
    language,
    name: '',
    default: false,
    forced: false,
    size: null,
    entries: 0,
    frames: 10,
    suffix: sub ? '.ass' : '.flac',
    fast: sub,
    full_read: !sub,
    ...extra,
  } satisfies ExtractItem
}

function episode(n: number): ExtractSource {
  return {
    path: `D:\\Season\\Show.S01E0${n}.mkv`,
    error: '',
    items: [
      track(0, 'audio', 'FLAC', 'jpn'),
      track(1, 'subtitles', 'SubStationAlpha', 'eng', { name: 'Full' }),
      track(2, 'subtitles', 'SubStationAlpha', 'jpn', { name: 'Signs & Songs' }),
      {
        ...track(3, 'attachment', '', ''),
        key: 'attachment:1',
        kind: 'attachment',
        id: 1,
        codec: 'font/ttf',
        name: 'Font.ttf',
        size: 2048,
        suffix: '',
        fast: false,
        full_read: false,
      },
    ],
  }
}

test('Tools › Batch extract: paste a folder, tick by filter, extract, and see each file finish', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  let socket: WebSocketRoute | undefined
  await page.routeWebSocket('**/api/events', (ws) => {
    socket = ws
  })
  const runs: unknown[] = []
  const idle: ExtractState = { running: false, folder: null, files: [] }
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (path === '/api/fs/kinds') return route.fulfill({ json: [{ path: 'D:\\Season', kind: 'folder' }] })
    if (path === '/api/tools/extract/identify')
      return route.fulfill({ json: { files: [episode(2), episode(1)], left: [] } })
    if (path === '/api/tools/extract/run') {
      const body = request.postDataJSON()
      runs.push(body)
      const files = body.files.map((f: { path: string; keys: string[] }) => ({
        ...f,
        status: 'queued',
        fraction: 0,
        written: [],
        kept: [],
        fell_back: [],
        full_read: false,
        error: '',
      }))
      return route.fulfill({ json: { running: true, folder: null, files } })
    }
    const responses: Record<string, unknown> = {
      '/api/auth/status': authStatus,
      '/api/tools/extract': idle,
      '/api/jobs': [],
      '/api/rule-sets': [],
      '/api/health': { ok: true, version: 'test' },
      '/api/profiles': { profiles: [{ id: 'default', name: 'Default' }], active: 'default' },
      '/api/preset-packs/managed': { presets: [], problems: [] },
      '/api/filter-presets': [],
    }
    await route.fulfill({ json: path in responses ? responses[path] : {} })
  })
  await page.goto('/#/tools')
  await expect(page.getByRole('heading', { name: 'Tools' })).toBeVisible()
  const list = page.getByRole('region', { name: 'Files to extract from' })
  await expect(list).toContainText('No files yet')

  // A pasted folder: its MKVs, listed E1 before E2 whatever order they came in
  await list.evaluate((node) => {
    const data = new DataTransfer()
    data.setData('text/plain', '"D:\\Season"')
    node.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }))
  })
  const files = list.getByRole('region')
  await expect(files).toHaveCount(2)
  await expect(files.first()).toHaveAccessibleName('Show.S01E01.mkv')
  await expect(files.first()).toContainText('Fast')
  await expect(files.first()).toContainText('Full read')

  // Every Japanese ASS track: the filter's parts together, in both files
  await page.getByLabel('Type').selectOption('subtitles')
  await page.getByLabel('Language').selectOption('jpn')
  await page.getByRole('button', { name: 'Tick 2', exact: true }).click()
  await expect(page.getByText('2 items from 2 files')).toBeVisible()
  // the audio by hand in one file: a full read, counted
  await files.first().getByRole('listitem').first().click()
  await expect(page.getByText('3 items from 2 files · 1 needs a full read')).toBeVisible()

  await page.screenshot({ path: '../build/queue-browser-results/batch-extract.png' })
  await page.getByRole('button', { name: 'Extract', exact: true }).click()
  await expect.poll(() => runs.length).toBe(1)
  expect(runs[0]).toEqual({
    files: [
      { path: 'D:\\Season\\Show.S01E01.mkv', keys: ['track:0', 'track:2'] },
      { path: 'D:\\Season\\Show.S01E02.mkv', keys: ['track:2'] },
    ],
    folder: null,
    chapters: 'xml',
    overwrite: false,
  })
  await expect(page.getByRole('button', { name: 'Cancel' })).toBeVisible()

  const done = (path: string, written: string[]) => ({
    path,
    keys: [],
    status: 'done',
    fraction: 1,
    written,
    kept: [],
    fell_back: [],
    full_read: false,
    error: '',
  })
  socket!.send(
    JSON.stringify({
      type: 'extract',
      state: {
        running: true,
        folder: null,
        files: [
          done('D:\\Season\\Show.S01E01.mkv', ['a.flac', 'a.ass']),
          { ...done('D:\\Season\\Show.S01E02.mkv', []), status: 'running', fraction: 0.4 },
        ],
      },
    }),
  )
  await expect(files.first()).toContainText('2 written')
  await expect(files.nth(1)).toContainText('40.0%')
  socket!.send(
    JSON.stringify({
      type: 'extract',
      state: {
        running: false,
        folder: null,
        files: [
          done('D:\\Season\\Show.S01E01.mkv', ['a.flac', 'a.ass']),
          done('D:\\Season\\Show.S01E02.mkv', ['b.ass']),
        ],
      },
    }),
  )
  await expect(page.getByText('Batch extract finished')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Extract', exact: true })).toBeVisible()
  expect(errors).toEqual([])
})

test("Batch extract's output choices are kept by the profile; ones this browser kept move to it, once", async ({
  page,
}) => {
  const old: ExtractOptions = { where: 'folder', folder: 'D:\\Subs', chapters: 'ogm', overwrite: false }
  const settings = { extract_options: null as ExtractOptions | null }
  const puts: ExtractOptions[] = []
  await page.routeWebSocket('**/api/events', () => {})
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/settings') {
      if (route.request().method() === 'PUT') {
        Object.assign(settings, route.request().postDataJSON())
        puts.push(settings.extract_options!)
      }
      return route.fulfill({ json: settings })
    }
    const responses: Record<string, unknown> = {
      '/api/auth/status': authStatus,
      '/api/tools/extract': { running: false, folder: null, files: [] },
      '/api/health': { ok: true, version: 'test' },
      '/api/preset-packs/managed': { presets: [], problems: [] },
      '/api/profiles': { profiles: [{ id: 'default', name: 'Default' }], active: 'default' },
    }
    return route.fulfill({ json: responses[path] ?? [] })
  })
  const where = page.getByLabel('Write to')
  const folder = page.getByRole('textbox', { name: 'Output folder' })
  await page.goto('/#/queue')
  await page.evaluate((v) => localStorage.setItem('videoforge.extract', JSON.stringify(v)), old)
  await page.goto('/#/tools')
  await expect(folder).toHaveValue('D:\\Subs')
  await expect.poll(() => puts).toEqual([old])

  await folder.press('End')
  await folder.pressSequentially('\\Season 1') // typed fast: whatever is saved last is the whole path
  await page.getByRole('checkbox', { name: 'Replace files already there' }).click()
  const chosen = { ...old, folder: 'D:\\Subs\\Season 1', overwrite: true }
  await expect.poll(() => settings.extract_options).toEqual(chosen)
  await page.reload()
  await expect(folder).toHaveValue(chosen.folder)

  // Another profile, with nothing chosen, read as the tool opens again: the defaults, and nothing is saved
  const sent = puts.length
  settings.extract_options = null
  await page.getByRole('button', { name: 'Log', exact: true }).click()
  await page.getByRole('button', { name: 'Tools', exact: true }).click()
  await expect(where).toHaveValue('source')
  await expect(page.getByRole('checkbox', { name: 'Replace files already there' })).not.toBeChecked()
  expect(puts).toHaveLength(sent)
})
