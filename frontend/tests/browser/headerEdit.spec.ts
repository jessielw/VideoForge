import { test, expect } from '@playwright/test'
import type { HeaderChange, HeaderFile, HeaderFlag, HeaderTrack } from '../../src/lib/types.ts'
import { authStatus } from './authStatus.ts'

const OFF: Record<HeaderFlag, boolean> = {
  default: false,
  forced: false,
  enabled: true,
  hearing_impaired: false,
  visual_impaired: false,
  text_descriptions: false,
  original: false,
  commentary: false,
}

function track(id: number, kind: HeaderTrack['kind'], format: string, language: string, name = '', flags = {}) {
  return {
    id,
    number: id + 1,
    kind,
    codec: '',
    format,
    language,
    name,
    flags: { ...OFF, ...flags },
  } satisfies HeaderTrack
}

function episode(n: number): HeaderFile {
  return {
    path: `D:\\Season\\Show.S01E0${n}.mkv`,
    title: 'Old title',
    error: '',
    tracks: [
      track(0, 'audio', 'FLAC', 'ja', '', { default: true }),
      track(1, 'subtitles', 'SubStationAlpha', 'en', 'Full', { default: true }),
      track(2, 'subtitles', 'SubStationAlpha', 'ja', 'Signs'),
    ],
  }
}

/** The file as mkvpropedit leaves it: the change applied. */
function written(change: HeaderChange): HeaderFile {
  const file = episode(Number(change.path.match(/E0(\d)/)![1]))
  return {
    ...file,
    title: change.title ?? file.title,
    tracks: file.tracks.map((t) => {
      const c = change.tracks.find((x) => x.number === t.number)
      return c
        ? { ...t, name: c.name ?? t.name, language: c.language ?? t.language, flags: { ...t.flags, ...c.flags } }
        : t
    }),
  }
}

test('Tools › Header edit: tick by filter, stage names, flags and titles, then write each file', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.routeWebSocket('**/api/events', () => {})
  const writes: HeaderChange[] = []
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (path === '/api/fs/kinds') return route.fulfill({ json: [{ path: 'D:\\Season', kind: 'folder' }] })
    if (path === '/api/tools/header/read') return route.fulfill({ json: { files: [episode(2), episode(1)], left: [] } })
    if (path === '/api/tools/header/write') {
      const change = request.postDataJSON() as HeaderChange
      writes.push(change)
      return route.fulfill({ json: written(change) })
    }
    const responses: Record<string, unknown> = {
      '/api/auth/status': authStatus,
      '/api/tools/extract': { running: false, folder: null, files: [] },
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
  await page.getByRole('tab', { name: 'Header edit' }).click()
  const list = page.getByRole('region', { name: 'Files to edit' })
  await list.evaluate((node) => {
    const data = new DataTransfer()
    data.setData('text/plain', 'D:\\Season')
    node.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }))
  })
  const files = list.getByRole('region')
  await expect(files).toHaveCount(2)
  await expect(files.first()).toHaveAccessibleName('Show.S01E01.mkv')

  // every Japanese subtitle track: the only default subtitle, named from its language and flags
  await page.getByLabel('Type').selectOption('subtitles')
  await page.getByLabel('Language', { exact: true }).first().selectOption('ja')
  await page.getByRole('button', { name: 'Tick 2', exact: true }).click()
  const form = page.getByRole('group', { name: 'Change ticked tracks' })
  await form.getByLabel('Name').selectOption('auto')
  await form.getByLabel('Default').selectOption('only')
  await form.getByRole('button', { name: 'Apply to 2 tracks' }).click()
  await form.getByLabel("Every file's title").selectOption('file')
  await form.getByRole('button', { name: 'Apply to 2 files' }).click()

  const first = files.first()
  await expect(first.getByRole('textbox', { name: /^Title of/ })).toHaveValue('Show.S01E01')
  await expect(first.getByRole('listitem').nth(2)).toContainText('"Japanese"')
  await expect(page.getByText('6 changes staged in 2 files')).toBeVisible()
  await page.screenshot({ path: '../build/queue-browser-results/header-edit.png' })

  await page.getByRole('button', { name: 'Write 2 files' }).click()
  await expect(page.getByText('2 files written')).toBeVisible()
  expect(writes.sort((a, b) => a.path.localeCompare(b.path))).toEqual([
    {
      path: 'D:\\Season\\Show.S01E01.mkv',
      title: 'Show.S01E01',
      tracks: [
        { number: 2, kind: 'subtitles', flags: { default: false } },
        { number: 3, kind: 'subtitles', name: 'Japanese', flags: { default: true } },
      ],
    },
    {
      path: 'D:\\Season\\Show.S01E02.mkv',
      title: 'Show.S01E02',
      tracks: [
        { number: 2, kind: 'subtitles', flags: { default: false } },
        { number: 3, kind: 'subtitles', name: 'Japanese', flags: { default: true } },
      ],
    },
  ])
  // read back: nothing staged, the new values shown as the file's own
  await expect(page.getByText('No changes staged.')).toBeVisible()
  await expect(first.getByRole('listitem').nth(2)).toContainText('"Japanese"')
  expect(errors).toEqual([])
})
