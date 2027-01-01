import { test, expect, type Page } from '@playwright/test'
import type { JobDetail, Overrides, RuleSet, SubTrack } from '../../src/lib/types.ts'
import { authStatus } from './authStatus.ts'

const sub = (id: number, language: string, title: string, flags: Partial<SubTrack> = {}): SubTrack => ({
  key: `id:${id}`,
  id,
  index: id,
  format: 'srt',
  language,
  title,
  default: false,
  forced: false,
  hearing_impaired: false,
  visual_impaired: false,
  commentary: false,
  original: false,
  element_count: null,
  external_path: null,
  detected: {},
  ...flags,
})

async function fixture(page: Page, extra: SubTrack[] = []) {
  const errors: string[] = []
  const saves: Overrides[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  const subs = [
    sub(2, 'en', ''),
    sub(3, 'en', '', { forced: true }),
    sub(4, 'es-419', 'Spanish', { hearing_impaired: true }),
    sub(5, 'fr-CA', ''), // left out: not named
    ...extra,
  ]
  const video = {
    source_filter: 'ffms2' as const,
    crop: { left: 0, top: 0, right: 0, bottom: 0 },
    resize: null,
    filters: [],
    custom: null,
    pulldown: false,
  }
  const encoder = {
    encoder: 'x265' as const,
    rate_control: 'crf' as const,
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
  }
  const mux = {
    container: 'mkv',
    extra: '',
    pgs_zlib: false,
    name_template: '',
    template_file_name: false,
    template_title: false,
    name_suffix: '',
  }
  const job: JobDetail = {
    id: 'names',
    name: 'Subtitle names',
    label: '',
    group: null,
    group_name: '',
    source: 'D:/Show.mkv',
    rule_set: 'manual',
    status: 'ready',
    progress: null,
    issue: '',
    issue_counts: { block: 0, warn: 0 },
    output: null,
    encoder: 'x265',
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
    subs: 3,
    issues: [],
    steps: {},
    made: null,
    plan: {
      encode_path: null,
      resolution: '1080p',
      original_language: 'en',
      chapters_path: null,
      audio: [],
      subs: subs.slice(0, 3).map((s) => ({
        source: s,
        slot: '',
        language: s.language,
        title: s.title,
        default: false,
        forced: s.forced,
        hearing_impaired: s.hearing_impaired,
        visual_impaired: false,
        commentary: false,
        original: false,
      })),
      burn: null,
      issues: [],
      rule_set: 'manual',
    },
    output_name: null,
    output_title: null,
    color_args: null,
    target: null,
    sample: null,
    search: null,
    compare: { encode: false, sample: false, filters: false },
    tracks: { video: null, audio: [], subs, has_chapters: false, count: 4 },
    spec: {
      id: 'names',
      rule_set: 'manual',
      inputs: { source: 'D:/Show.mkv', encode: null, subtitles: [], chapters: null, encode_state: '', audio: [] },
      video,
      encoder,
      mux,
      overrides: {
        original_language: null,
        audio_track_ids: null,
        order: null,
        copies: [],
        tracks: {
          'id:5': {
            exclude: true,
            language: null,
            title: null,
            flags: {},
            action: null,
            bitrate_kbps: null,
            layout: null,
            options: {},
          },
        },
      },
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
  const ruleSet: RuleSet = {
    id: 'manual',
    name: 'Manual',
    default: true,
    container: 'mkv',
    containers: [{ id: 'mkv', label: 'MKV', extension: '.mkv', tool: 'mkvmerge' }],
    external_subtitles: true,
    track_editor: true,
    track_properties: [],
    defaults: {
      video,
      encoder,
      template: { video, encoder, mux, qpf: false, crop_mode: 'keep', audio: null, subs: null },
    },
  }
  await page.routeWebSocket('**/api/events', () => {})
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (path === '/api/jobs/names' && request.method() === 'PATCH') {
      job.spec.overrides = request.postDataJSON().overrides
      saves.push(structuredClone(job.spec.overrides))
    }
    const responses: Record<string, unknown> = {
      '/api/auth/status': authStatus,
      '/api/jobs': [job],
      '/api/jobs/names': job,
      '/api/rule-sets': [ruleSet],
      '/api/presets': { video: [], encoder: [], audio: [], template: [], template_defaults: {}, encoder_starters: [] },
      '/api/nodes': { nodes: [], default: '' },
      '/api/health': { ok: true, version: 'test' },
      '/api/profiles': { profiles: [{ id: 'default', name: 'Default' }], active: 'default' },
      '/api/filter-presets': [],
      '/api/config': { subs_first: ['en'], subs_kinds: true }, // the Sort menu's label
      // the server's sort (core/subtitle_order.py; tested there): one order per way
      '/api/jobs/names/track-order':
        request.method() === 'POST' && request.postDataJSON().by === 'title'
          ? { keys: ['id:2', 'id:3', 'id:6', 'id:5', 'id:4'] }
          : { keys: ['id:3', 'id:2', 'id:5', 'id:6'] }, // id:4 missing: kept after the rest
      '/api/config/encoders': [],
      '/api/plugins/updates': [],
      '/api/config/video-options/x265': { dashes: '--', options: [] },
    }
    if (!(path in responses)) throw new Error(`Unexpected subtitle names request: ${path}`)
    await route.fulfill({ json: responses[path] })
  })
  await page.goto('/#/queue/names')
  await page.getByRole('tab', { name: 'Subtitles', exact: true }).click()
  return { saves, errors }
}

const titles = (o: Overrides | undefined) =>
  Object.fromEntries(Object.entries(o?.tracks ?? {}).map(([k, v]) => [k, v.title]))

test('Name subtitles titles the untitled kept tracks, then all of them, from language and flags', async ({ page }) => {
  const { saves, errors } = await fixture(page)
  const menu = page.getByRole('button', { name: /Name subtitles/ })
  await menu.click()
  await expect(page.getByRole('menuitem', { name: /Name untitled tracks/ })).toContainText('2')
  await page.getByRole('menuitem', { name: /Name untitled tracks/ }).click()
  await expect.poll(() => titles(saves.at(-1))).toEqual({ 'id:2': 'English', 'id:3': 'English (Forced)', 'id:5': null })

  await menu.click()
  await page.getByRole('menuitem', { name: 'Rename all kept tracks' }).click()
  await expect
    .poll(() => titles(saves.at(-1)))
    .toEqual({
      'id:2': 'English',
      'id:3': 'English (Forced)',
      'id:4': 'Spanish (Latin America) (SDH)',
      'id:5': null,
    })
  expect(errors).toEqual([])
})

test('a subtitle file named _trackN_ says which input track it took its title from', async ({ page }) => {
  // MKV: the file's _trackN_ is the track number, mkvmerge id + 1, so input track #2 is _track3_
  const { errors } = await fixture(page, [
    sub(6, 'en', 'English (Forced)', { external_path: 'D:/Show_track3_[eng].srt', title_from: 2, forced: true }),
  ])
  await page.getByText('(title inferred from input track #2)').hover()
  const tip = page.locator('[data-slot="tooltip-content"]')
  await expect(tip).toContainText('The _trackN_ in its name matches input track #2')
  await expect(tip).not.toContainText('_track2_')
  expect(errors).toEqual([])
})

test('Sort saves the server order like a drag', async ({ page }) => {
  const { saves, errors } = await fixture(page, [sub(6, 'de', 'Deutsch')])
  const menu = page.getByRole('button', { name: /^Sort/ })
  await menu.click()
  await expect(page.getByRole('menu')).toContainText('First: English. Each language: forced, full, SDH, commentary')
  await page.getByRole('menuitem', { name: 'By language' }).click()
  await expect.poll(() => saves.at(-1)?.order).toEqual(['id:3', 'id:2', 'id:5', 'id:6', 'id:4'])

  await menu.click()
  await page.getByRole('menuitem', { name: 'By title' }).click()
  await expect.poll(() => saves.at(-1)?.order).toEqual(['id:2', 'id:3', 'id:6', 'id:5', 'id:4'])
  expect(errors).toEqual([])
})
