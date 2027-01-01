import { test, expect, type Page } from '@playwright/test'
import type { AudioEncodeInfo, AudioTrack, JobDetail, Overrides, RuleSet, SubTrack } from '../../src/lib/types.ts'
import { authStatus } from './authStatus.ts'

// A rule set with its own rules (track_editor + picks_tracks): the editor starts from each track's auto values.
const sub = (id: number, language: string, title: string, format: string, auto: SubTrack['auto']): SubTrack => ({
  key: `id:${id}`,
  id,
  index: id,
  format,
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
  auto,
})

async function fixture(page: Page, seed?: (job: JobDetail) => void) {
  const errors: string[] = []
  const saves: Overrides[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  const audio: AudioTrack = {
    key: 'id:1',
    id: 1,
    index: 0,
    codec: 'truehd',
    layout: '7.1',
    language: 'en',
    title: 'Surround 7.1',
    default: true,
    forced: false,
    hearing_impaired: false,
    visual_impaired: false,
    commentary: false,
    original: false,
    atmos: false,
    dtsx: false,
    bitrate_kbps: null,
    delay_ms: 0,
    format_name: 'TrueHD',
    detected: {},
    sample_rate: 48000,
    bit_depth: 24,
    size_bytes: null,
    duration_ms: null,
    copy: 0,
    auto: { kept: true, title: 'DDP 5.1', language: 'en', action: 'ddp', layout: '5.1', bitrate_kbps: 640 },
  }
  const subs = [
    sub(2, 'en-US', 'English', 'srt', { kept: true, title: 'English (SRT)', language: 'en' }),
    sub(3, 'fr', '', 'pgs', { kept: false }), // the rules leave it out
  ]
  const ddp: AudioEncodeInfo = {
    id: 'ddp',
    label: 'DDP',
    codec: 'eac3',
    layouts: ['2.0', '5.1'],
    bitrates: { 2: 256, 6: 640 },
    bitrate_choices: [],
    bitrate_range: [32, 1024],
    per_channel_max: null,
    layout_rates: {},
    vbr_default: false,
    default_max: null,
    adds_no_speakers: false,
    upmixes_50: false,
    modes: [],
    missing: [],
    options: [],
  }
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
    id: 'auto',
    name: 'Rules',
    label: '',
    group: null,
    group_name: '',
    source: 'D:/Film.mkv',
    rule_set: 'group',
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
    subs: 1,
    issues: [],
    steps: {},
    made: null,
    plan: {
      encode_path: null,
      resolution: '1080p',
      original_language: 'en',
      chapters_path: null,
      audio: [
        {
          source: audio,
          action: 'ddp',
          out_codec: 'eac3',
          out_layout: '5.1',
          out_atmos: false,
          bitrate_kbps: 640,
          upmix_50: false,
          language: 'en',
          title: 'DDP 5.1',
          default: true,
          forced: false,
          hearing_impaired: false,
          commentary: false,
          original: false,
          visual_impaired: false,
          options: {},
          sync_ms: 0,
        },
      ],
      subs: [
        {
          source: subs[0],
          slot: 'en_srt',
          language: 'en',
          title: 'English (SRT)',
          default: false,
          forced: false,
          hearing_impaired: false,
          visual_impaired: false,
          commentary: false,
          original: false,
        },
      ],
      burn: null,
      issues: [],
      rule_set: 'group',
    },
    output_name: null,
    output_title: null,
    color_args: null,
    target: null,
    sample: null,
    search: null,
    compare: { encode: false, sample: false, filters: false },
    tracks: { video: null, audio: [audio], subs, has_chapters: false, count: 3 },
    spec: {
      id: 'auto',
      rule_set: 'group',
      inputs: { source: 'D:/Film.mkv', encode: null, subtitles: [], chapters: null, encode_state: '', audio: [] },
      video,
      encoder,
      mux,
      overrides: { original_language: 'en', audio_track_ids: null, order: null, copies: [], tracks: {} },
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
  seed?.(job)
  const ruleSet: RuleSet = {
    id: 'group',
    name: 'Group',
    default: true,
    container: 'mkv',
    containers: [{ id: 'mkv', label: 'MKV', extension: '.mkv', tool: 'mkvmerge' }],
    external_subtitles: true,
    track_editor: true,
    picks_tracks: true,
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
    if (path === '/api/jobs/auto' && request.method() === 'PATCH') {
      job.spec.overrides = request.postDataJSON().overrides
      saves.push(structuredClone(job.spec.overrides))
    }
    const responses: Record<string, unknown> = {
      '/api/auth/status': authStatus,
      '/api/jobs': [job],
      '/api/jobs/auto': job,
      '/api/rule-sets': [ruleSet],
      '/api/presets': { video: [], encoder: [], audio: [], template: [], template_defaults: {}, encoder_starters: [] },
      '/api/nodes': { nodes: [], default: '' },
      '/api/health': { ok: true, version: 'test' },
      '/api/profiles': { profiles: [{ id: 'default', name: 'Default' }], active: 'default' },
      '/api/filter-presets': [],
      '/api/config': { appearance: null },
      '/api/config/encoders': [ddp],
      '/api/plugins/updates': [],
      '/api/config/video-options/x265': { dashes: '--', options: [] },
    }
    if (!(path in responses)) throw new Error(`Unexpected track auto request: ${path}`)
    await route.fulfill({ json: responses[path] })
  })
  await page.goto('/#/queue/auto')
  return { saves, errors }
}

test("the editor shows the rule set's picks and saves only what differs from them", async ({ page }) => {
  const { saves, errors } = await fixture(page)
  await page.getByRole('tab', { name: 'Subtitles', exact: true }).click()
  const rows = page.getByRole('listitem')
  await expect(rows.nth(0).getByRole('textbox', { name: 'Title' })).toHaveValue('English (SRT)')
  await expect(rows.nth(1).getByRole('checkbox', { name: 'In the output' })).not.toBeChecked()
  await expect(page.getByText('1 of 2 in the output')).toBeVisible()

  await rows.nth(1).getByRole('checkbox', { name: 'In the output' }).click() // keep what the rules left out
  await expect.poll(() => saves.at(-1)?.tracks['id:3']?.exclude).toBe(false)
  expect(saves.at(-1)?.order).toBeNull() // no move: the rule set still orders the tracks

  const title = rows.nth(0).getByRole('textbox', { name: 'Title' })
  await title.fill('English')
  await title.press('Enter')
  await expect.poll(() => saves.at(-1)?.tracks['id:2']?.title).toBe('English')
  // a field changed by hand: a solid foreground border, never a status colour
  await expect(title).toHaveClass(/(^|\s)border-foreground(\s|$)/)
  await expect(title).not.toHaveClass(/border-(info|warning)/)
  await title.fill('English (SRT)') // back to the rules' title: no override
  await title.press('Enter')
  await expect.poll(() => saves.at(-1)?.tracks['id:2']).toBeUndefined()

  // no Default property: the plan's Default shows read-only, and only on the track it marks
  await expect(rows.nth(0).getByLabel('Default (set by the rule set)')).toHaveCount(0)
  await page.getByRole('tab', { name: 'Audio', exact: true }).click()
  await expect(page.getByRole('listitem').nth(0).getByLabel('Default (set by the rule set)')).toBeVisible()
  await expect(page.getByRole('button', { name: /^Default/ })).toHaveCount(0) // nothing to press
  const action = page.getByRole('combobox', { name: 'Copy or encode' })
  await expect(page.locator('label', { hasText: 'Copy or encode' })).toBeVisible() // a visible label names it
  await expect(page.getByLabel('Copy or encode')).toHaveValue('ddp')
  await expect(action).toHaveValue('ddp')
  await action.selectOption('copy')
  await expect.poll(() => saves.at(-1)?.tracks['id:1']?.action).toBe('copy')
  await action.selectOption('ddp')
  await expect.poll(() => saves.at(-1)?.tracks['id:1']).toBeUndefined()
  expect(errors).toEqual([])
})

test('a field the template set has a dashed neutral border, not a status colour', async ({ page }) => {
  const set = {
    exclude: null,
    language: null,
    title: 'English',
    flags: {},
    action: null,
    bitrate_kbps: null,
    layout: null,
    options: {},
  }
  const { errors } = await fixture(page, (job) => {
    job.spec.overrides.tracks['id:2'] = set
    job.spec.subs_from_template = { tracks: { 'id:2': set }, copies: [], order: null }
  })
  await page.getByRole('tab', { name: 'Subtitles', exact: true }).click()
  const title = page.getByRole('listitem').nth(0).getByRole('textbox', { name: 'Title' })
  await expect(title).toHaveClass(/(^|\s)border-dashed(\s|$)/)
  await expect(title).toHaveClass(/(^|\s)border-muted-foreground(\s|$)/)
  await expect(title).not.toHaveClass(/border-(info|warning)/)
  expect(errors).toEqual([])
})
