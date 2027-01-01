// Thin typed client for /api. Errors carry the server's `detail` message.
import type {
  TemplateSubs,
  ActionSetting,
  CustomAudioEncoder,
  AudioEncodeInfo,
  AudioBundle,
  AudioPresetSettings,
  ClipInfo,
  CommandStep,
  ConfigState,
  ConfigurationBundle,
  ConfigurationPreview,
  CatalogPlugin,
  PluginCatalog,
  PluginInventory,
  PluginPreview,
  Crop,
  CvvdpGpus,
  DirListing,
  EncoderName,
  EncoderSettings,
  EncoderBundle,
  ExtractOptions,
  ExtractSource,
  ExtractState,
  IndexSource,
  IndexState,
  SourceFilter,
  HeaderChange,
  HeaderFile,
  FilterPreset,
  FilterStep,
  NamePolicy,
  NodeAccess,
  MachineUsage,
  NodesState,
  Machine,
  NameTokens,
  JobDetail,
  JobSpec,
  JobSummary,
  MatchResult,
  SubtitleTiming,
  SubtitlePreview,
  NotificationDestination,
  PathKind,
  PresetKind,
  Presets,
  PresetPack,
  ManagedPresets,
  PresetPackPreview,
  PreviewStage,
  ImportAction,
  ImportPlan,
  Priority,
  ProfileList,
  RuleSet,
  ReusableVideoTrack,
  IdleStart,
  QueueState,
  ReuseJob,
  StepOutput,
  ToolCheck,
  ScriptCheck,
  ScriptParts,
  SearchMetric,
  Template,
  TemplateBundle,
  VideoSettings,
} from './types'
import type { AppearanceSettings } from './appearance'
import { login, type AuthMode, type AuthStatus } from './auth.svelte'

export type OutputFolder = { path: string; pinned: boolean }
export type Settings = {
  output_dir: string
  last_dir: string
  output_folders: OutputFolder[]
  output_default: string
  recent_dirs: string[] // the folders a Browse picked from lately, newest first
  recent_dir?: string // PUT only: one folder used now, moved to the front of recent_dirs
  output_beside_source: boolean | null // New jobs: save next to each source; null = never chosen in this profile
  extract_options: ExtractOptions | null // Batch extract's; null = never chosen in this profile
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message)
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (res.status === 401 && !path.startsWith('/api/auth/')) login.needed = true
  if (!res.ok) {
    let message = `${res.status} ${res.statusText}`
    try {
      const data = await res.json()
      if (data?.detail) message = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, message)
  }
  return (await res.json()) as T
}

async function pluginZip<T>(path: string, file: File): Promise<T> {
  const res = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/zip' }, body: file })
  if (!res.ok) {
    const error = await res.json().catch(() => null)
    throw new ApiError(res.status, error?.detail ?? `${res.status} ${res.statusText}`)
  }
  return res.json() as Promise<T>
}

const get = <T>(path: string) => request<T>('GET', path)
const post = <T>(path: string, body: unknown = {}) => request<T>('POST', path, body)
// An import keeps a preset of the same name and adds a numbered copy (Keep both), or replaces it.
const keep = (keepBoth: boolean) => (keepBoth ? '?keep_both=true' : '')
const patch = <T>(path: string, body: unknown) => request<T>('PATCH', path, body)

export interface InputSlots {
  sources: string[]
  encodes: string[]
  subtitles: string[]
  chapters: string[]
  rule_set: string
  work_subfolder?: string
  assign?: Record<string, string | null> // file -> source (null: no source), matched by hand
  subtitle_languages?: Record<string, string> // file -> language for matched subtitles tagged und
  encode_tracks?: Record<string, number | null> // reuse file -> mkvmerge video track ID
}

// A job's files, each replaced when given (a folder adds its files of that kind).
export interface InputChanges {
  subtitles?: string[]
  audio?: string[]
  chapters?: string | null
  encode?: string | null
  encode_track_id?: number | null
}

export type SpecChanges = Partial<
  Pick<
    JobSpec,
    | 'video'
    | 'encoder'
    | 'overrides'
    | 'output_dir'
    | 'output_policy'
    | 'qpf'
    | 'rule_set'
    | 'mux'
    | 'label'
    | 'output_name'
  >
> & {
  inputs?: InputChanges
  template?: Template // applied first: the whole run's settings
  container?: string // the container alone; the job keeps its extra muxer arguments
  original_language?: string | null // a batch's (apply): only that in each job's overrides; null reads it again
}

export const api = {
  authStatus: () => get<AuthStatus>('/api/auth/status'),
  login: (username: string, password: string) => post<{ ok: boolean }>('/api/auth/login', { username, password }),
  logout: () => post<{ ok: boolean }>('/api/auth/logout'),
  // enabled false removes the login; a password left out keeps the current one
  saveAuth: (body: {
    enabled: boolean
    username?: string
    password?: string
    required?: AuthMode
    trust_cgnat?: boolean
  }) => request<AuthStatus>('PUT', '/api/auth/settings', body),
  newApiKey: () => post<AuthStatus>('/api/auth/api-key'),
  health: () => get<{ ok: boolean; version: string; local: boolean }>('/api/health'),
  // the server computer's time: now (epoch seconds), its offset east of UTC in minutes, its zone's name
  clock: () => get<{ now: number; utc_offset: number; zone: string }>('/api/clock'),
  // this server session's app log: its last lines, its file (null: none could be made) and the logs folder
  appLog: (tail?: number) =>
    get<{ path: string | null; folder: string; lines: string[] }>(`/api/app-log${tail ? `?tail=${tail}` : ''}`),
  ruleSets: () => get<RuleSet[]>('/api/rule-sets'),
  presets: () => get<Presets>('/api/presets'),
  exportAudio: (bundle: AudioBundle) => post<AudioBundle>('/api/presets/audio/export', bundle),
  previewAudio: (bundle: unknown, keepBoth = false) =>
    post<{ bundle: AudioBundle } & ImportPlan>(`/api/presets/audio/preview${keep(keepBoth)}`, bundle),
  importAudio: (bundle: AudioBundle, keepBoth = false) =>
    post<{ presets: Presets } & ImportPlan>(`/api/presets/audio/import${keep(keepBoth)}`, bundle),
  exportEncoders: (bundle: EncoderBundle) => post<EncoderBundle>('/api/presets/encoders/export', bundle),
  previewEncoders: (bundle: unknown, keepBoth = false) =>
    post<{ bundle: EncoderBundle } & ImportPlan>(`/api/presets/encoders/preview${keep(keepBoth)}`, bundle),
  importEncoders: (bundle: EncoderBundle, keepBoth = false) =>
    post<{ presets: Presets } & ImportPlan>(`/api/presets/encoders/import${keep(keepBoth)}`, bundle),
  exportTemplates: (bundle: TemplateBundle) => post<TemplateBundle>('/api/presets/templates/export', bundle),
  previewTemplates: (bundle: unknown, keepBoth = false) =>
    post<{ bundle: TemplateBundle } & ImportPlan>(`/api/presets/templates/preview${keep(keepBoth)}`, bundle),
  importTemplates: (bundle: TemplateBundle, keepBoth = false) =>
    post<{ presets: Presets } & ImportPlan>(`/api/presets/templates/import${keep(keepBoth)}`, bundle),
  filterPresets: () => get<FilterPreset[]>('/api/filter-presets'),
  nameTokens: () => get<NameTokens>('/api/name-tokens'),
  savePreset: (kind: PresetKind, name: string, data: unknown) =>
    request<Presets>('PUT', `/api/presets/${kind}/${encodeURIComponent(name)}`, data),
  saveEncoderPreset: (preset: { name?: string; label: string; group: string[]; data: EncoderSettings }) =>
    post<Presets>('/api/presets/encoder', preset),
  saveAudioPreset: (preset: { name?: string; label: string; group: string[]; data: AudioPresetSettings }) =>
    post<Presets>('/api/presets/audio', preset),
  deletePreset: (kind: PresetKind, name: string) =>
    request<Presets>('DELETE', `/api/presets/${kind}/${encodeURIComponent(name)}`),
  deletePresets: (kind: PresetKind, names: string[]) => post<Presets>('/api/presets/delete', { kind, names }),
  renamePreset: (kind: PresetKind, name: string, to: string) =>
    post<Presets>(`/api/presets/${kind}/${encodeURIComponent(name)}/rename`, { to }),
  setTemplateDefault: (ruleSet: string, name: string | null) =>
    request<Presets>('PUT', `/api/presets/template-default/${encodeURIComponent(ruleSet)}`, { name }),
  setSubsDefault: (subs: TemplateSubs | null) => request<Presets>('PUT', '/api/presets/subs-default', subs),
  config: () => get<ConfigState>('/api/config'),
  plugins: () => get<PluginInventory>('/api/plugins'),
  previewPlugin: (file: File) => pluginZip<PluginPreview>('/api/plugins/preview', file),
  installPlugin: (file: File, revision: string, replace: boolean) =>
    pluginZip<PluginInventory>(
      `/api/plugins/import?${new URLSearchParams({ revision, replace: String(replace) })}`,
      file,
    ),
  pluginCatalog: (fresh = false) => get<PluginCatalog>(`/api/plugins/catalog${fresh ? '?fresh=true' : ''}`),
  pluginUpdates: () => get<CatalogPlugin[]>('/api/plugins/updates'),
  installFromCatalog: (repository: string, id: string, version: string) =>
    post<PluginInventory>('/api/plugins/catalog/install', { repository, id, version }),
  addPluginRepository: (url: string, token: string) => post<PluginCatalog>('/api/plugins/repositories', { url, token }),
  removePluginRepository: (url: string) => post<PluginCatalog>('/api/plugins/repositories/remove', { url }),
  removePlugin: (id: string, revision: string) => post<PluginInventory>('/api/plugins/remove', { id, revision }),
  enablePlugin: (id: string, enabled: boolean) =>
    request<PluginInventory>('PUT', '/api/plugins/enabled', { id, enabled }),
  pluginSettings: (id: string, values: Record<string, unknown>, reset: string[] = []) =>
    request<PluginInventory>('PUT', '/api/plugins/settings', { id, values, reset }),
  exportConfiguration: () => get<ConfigurationBundle>('/api/configuration/export'),
  exportPresetPack: (bundle: PresetPack) => post<PresetPack>('/api/preset-packs/export', bundle),
  managedPresets: () => get<ManagedPresets>('/api/preset-packs/managed'),
  resetManagedPreset: (preset: { plugin: string; kind: PresetKind; key: string }) =>
    post<{ name: string; presets: Presets }>('/api/preset-packs/managed/reset', preset),
  previewPresetPack: (bundle: unknown, keepBoth = false) =>
    post<PresetPackPreview>(`/api/preset-packs/preview${keep(keepBoth)}`, bundle),
  importPresetPack: (bundle: PresetPack, keepBoth = false) =>
    post<{ presets: Presets; names: Record<PresetKind, string[]>; actions: Record<PresetKind, ImportAction[]> }>(
      `/api/preset-packs/import${keep(keepBoth)}`,
      bundle,
    ),
  previewConfiguration: (bundle: unknown) => post<ConfigurationPreview>('/api/configuration/preview', bundle),
  // into: a new profile (its name), or a profile (its id); switch: make it the active one too
  importConfiguration: (bundle: ConfigurationBundle, into: { new: string } | { profile: string }, switchTo: boolean) =>
    post<ProfileList & { config: ConfigState; presets: Presets; warnings: string[]; profile: string }>(
      `/api/configuration/import?${new URLSearchParams({ ...into, switch: String(switchTo) })}`,
      bundle,
    ),
  profiles: () => get<ProfileList>('/api/profiles'),
  // copy: start from the active profile's configuration; else a fresh install's
  createProfile: (name: string, copy: boolean) => post<ProfileList>('/api/profiles', { name, copy }),
  renameProfile: (id: string, name: string) =>
    request<ProfileList>('PATCH', `/api/profiles/${encodeURIComponent(id)}`, { name }),
  deleteProfile: (id: string) => request<ProfileList>('DELETE', `/api/profiles/${encodeURIComponent(id)}`),
  activateProfile: (id: string) =>
    post<ProfileList & { config: ConfigState; presets: Presets }>(`/api/profiles/${encodeURIComponent(id)}/activate`),
  resetConfiguration: (scopes: { settings: boolean; presets: boolean; jobs: boolean }) =>
    post<{ config: ConfigState; presets: Presets; backup: string; removed: string[] }>(
      '/api/configuration/reset',
      scopes,
    ),
  saveConfig: (changes: {
    tools?: Record<string, string | null>
    x265_avx512?: boolean
    concurrency?: ConfigState['concurrency']
    roots?: string[] | null
    rule_set?: string | null
    index_waits_for_disk?: boolean
    index_during_video?: boolean
    sample_quality?: boolean
    cvvdp_gpu?: string
    auto_index?: boolean
    auto_crop?: boolean
    naming?: Record<string, NamePolicy>
    parallel_audio?: number | null
    delete_work_dir?: boolean | null
    work_root?: string | null
    encoder_priority?: Priority | null
    tool_priority?: Priority | null
    notifications?: NotificationDestination[]
    actions?: ActionSetting[]
    disabled_plugins?: string[]
    custom_audio?: CustomAudioEncoder[]
    subs_first?: string[]
    subs_kinds?: boolean
    appearance?: AppearanceSettings
  }) => request<ConfigState>('PUT', '/api/config', changes),
  previewCustomAudio: (encoder: CustomAudioEncoder) =>
    post<{ problems: string[]; commands: string[] }>('/api/config/custom-audio/preview', encoder),
  testNotification: (url: string) => post<{ ok: boolean }>('/api/config/notifications/test', { url }),
  toolChecks: () => get<ToolCheck[]>('/api/config/tools'),
  // a video encoder's option names from its own help ([] when it isn't found)
  videoOptions: (encoder: EncoderName) =>
    get<{ dashes: string; options: { name: string; help: string }[] }>(`/api/config/video-options/${encoder}`),
  cvvdp: () => get<CvvdpGpus>('/api/config/cvvdp'),
  encoders: () => get<AudioEncodeInfo[]>('/api/config/encoders'),
  checkTool: (name: string, path: string) => post<ToolCheck>('/api/config/tools/check', { name, path }),
  settings: () => get<Settings>('/api/settings'),
  saveSettings: (s: Partial<Settings>) => request<Settings>('PUT', '/api/settings', s),

  shutdown: () => post<{ ok: boolean }>('/api/shutdown'),

  roots: () => get<string[]>('/api/fs/roots'),
  list: (path: string, extensions: string[] = [], programs = false) =>
    get<DirListing>(
      `/api/fs/list?path=${encodeURIComponent(path)}&extensions=${encodeURIComponent(extensions.join(','))}${programs ? '&programs=true' : ''}`,
    ),
  pathKinds: (paths: string[]) => post<PathKind[]>('/api/fs/kinds', { paths }),
  makeDir: (path: string, name: string) => post<{ path: string }>('/api/fs/mkdir', { path, name }),
  removeDir: (path: string) => post<{ path: string }>('/api/fs/rmdir', { path }), // empty folders only

  match: (slots: InputSlots) => post<MatchResult>('/api/match', slots),
  videoTracks: (path: string) => get<ReusableVideoTrack[]>(`/api/video-tracks?path=${encodeURIComponent(path)}`),
  // Whether each text subtitle's last line fits its source's length ({subtitle: source}); slow on a share.
  matchTiming: (pairs: Record<string, string>) => post<Record<string, SubtitleTiming>>('/api/match/timing', { pairs }),
  // Name patterns remembered from sets matched by hand; forget one (by shape) or all.
  matchPatterns: () => get<{ shape: string; position: number; example: string }[]>('/api/match/patterns'),
  forgetMatchPatterns: (shape?: string) =>
    post<{ forgotten: number }>('/api/match/patterns/forget', shape === undefined ? {} : { shape }),
  addJobs: (
    body: InputSlots & {
      original_language: string | null
      replace_existing?: string[]
      exclude_subtitles?: string[] // unticked in Matched files
      output_dir: string | null
      /** each job saves in its source's folder; output_dir is not used */
      output_beside_source?: boolean
      video?: Partial<VideoSettings>
      encoder?: EncoderSettings
      template?: Template
      /** this batch only; left out, Settings' value applies */
      auto_index?: boolean
      auto_crop?: boolean
      /** the new jobs go in a queue group of this name, when there are two or more */
      group_name?: string
      /** the machine they run on, "" for any; left out, Settings' value applies */
      node?: string
    },
  ) =>
    post<{
      added: string[]
      skipped: string[]
      unmatched: string[]
      kept: { source: string; id: string | null; name: string; status: string | null; reason: string }[]
    }>('/api/jobs', body),

  // The machines jobs run on. A new node's key, and a new key, are in that answer only.
  nodes: () => get<NodesState>('/api/nodes'),
  nodesUsage: () => get<Record<string, MachineUsage | null>>('/api/nodes/usage'), // the connected ones, by id
  addNode: (name: string, access: NodeAccess) =>
    post<NodesState & { id: string; key: string }>('/api/nodes', { name, access }),
  updateNode: (
    id: string,
    changes: Partial<Pick<Machine, 'name' | 'enabled' | 'takes' | 'access' | 'rules' | 'concurrency' | 'cache_gb'>>,
  ) => patch<NodesState>(`/api/nodes/${encodeURIComponent(id)}`, changes),
  removeNode: (id: string) => request<NodesState>('DELETE', `/api/nodes/${encodeURIComponent(id)}`),
  newNodeKey: (id: string) =>
    post<NodesState & { id: string; key: string }>(`/api/nodes/${encodeURIComponent(id)}/key`),
  orderNodes: (ids: string[]) => request<NodesState>('PUT', '/api/nodes/order', { ids }),
  setDefaultNode: (node: string) => request<NodesState>('PUT', '/api/nodes/default', { node }),
  testNodePath: (id: string, path: string) =>
    post<{ ok: boolean; node_path: string | null; error: string }>(`/api/nodes/${encodeURIComponent(id)}/test`, {
      path,
    }),
  setJobNode: (ids: string[], node: string) =>
    post<{ updated: string[]; skipped: Record<string, string> }>('/api/jobs/node', { ids, node }),
  takeBack: (id: string) => post<QueueState>(`/api/queue/take-back/${encodeURIComponent(id)}`),

  jobs: () => get<JobSummary[]>('/api/jobs'),
  job: (id: string) => get<JobDetail>(`/api/jobs/${id}`),
  update: (id: string, changes: SpecChanges) => patch<JobDetail>(`/api/jobs/${id}`, changes),
  // audio or subtitle track keys sorted with Settings' languages first; nothing is saved
  trackOrder: (id: string, kind: 'audio' | 'sub', by: 'language' | 'title') =>
    post<{ keys: string[] }>(`/api/jobs/${id}/track-order`, { kind, by }),
  sortSubs: (ids: string[], by: 'language' | 'title') =>
    post<{ updated: string[]; skipped: string[] }>('/api/jobs/sort-subs', { ids, by }),
  apply: (ids: string[], changes: SpecChanges) =>
    post<{ updated: string[]; skipped: string[] }>('/api/jobs/apply', { ids, ...changes }),
  applyCrop: (ids: string[], crop: Crop) =>
    post<{ updated: string[]; skipped: Record<string, string>; failed: Record<string, string> }>(
      '/api/jobs/apply-crop',
      { ids, crop },
    ),
  applyFilters: (ids: string[], filters: FilterStep[]) =>
    post<{ updated: string[]; skipped: Record<string, string>; failed: Record<string, string> }>(
      '/api/jobs/apply-filters',
      { ids, filters },
    ),
  remove: (ids: string[], workDirs = false) =>
    post<{ removed: string[]; deleted: string[]; kept: Record<string, string> }>('/api/jobs/remove', {
      ids,
      work_dirs: workDirs,
    }),
  removalPreview: (ids: string[]) =>
    post<{ folders: { id: string; path: string; bytes: number | null; error: string }[] }>(
      '/api/jobs/removal-preview',
      { ids },
    ),
  restore: (ids: string[]) => post<{ restored: string[] }>('/api/jobs/restore', { ids }),
  duplicate: (ids: string[]) => post<{ added: string[] }>('/api/jobs/duplicate', { ids }),
  // a job's file in its folder in the source's work folder; a path is a job file, a job folder or a <source>_tmp folder
  saveJobFiles: (ids: string[]) => post<{ saved: Record<string, string> }>('/api/jobs/save-files', { ids }),
  importJobs: (paths: string[]) =>
    post<{ added: string[]; skipped: { path: string; reason: string }[] }>('/api/jobs/import', { paths }),
  reorder: (ids: string[]) => post<{ ids: string[] }>('/api/jobs/reorder', { ids }),
  // the file manager at the job's output file or work folder (only for a browser on the server's computer)
  reveal: (id: string, target: 'output' | 'work') =>
    post<{ path: string }>(`/api/jobs/${encodeURIComponent(id)}/reveal`, { target }),
  // the jobs go just before `before` (null: at the end), into queue group `group` ('' for none)
  move: (ids: string[], before: string | null, group: string) =>
    post<{ ids: string[] }>('/api/jobs/move', { ids, before, group }),
  group: (ids: string[], name: string) => post<{ group: string }>('/api/jobs/group', { ids, name }),
  renameGroup: (id: string, name: string) => post(`/api/groups/${encodeURIComponent(id)}/rename`, { name }),
  ungroup: (id: string) => post(`/api/groups/${encodeURIComponent(id)}/ungroup`, {}),
  reprobe: (ids: string[]) => post('/api/jobs/reprobe', { ids }),
  log: (id: string) => get<{ lines: string[] }>(`/api/jobs/${id}/log`),
  commands: (id: string) => get<CommandStep[]>(`/api/jobs/${id}/commands`),
  editCommand: (id: string, step: string, lines: string[]) =>
    request<{ warnings: string[] }>('PUT', `/api/jobs/${id}/commands/${encodeURIComponent(step)}`, { lines }),
  resetCommand: (id: string, step: string) =>
    request<{ warnings: string[] }>('DELETE', `/api/jobs/${id}/commands/${encodeURIComponent(step)}`),
  dismissEditsReset: (id: string) => request<{ id: string }>('DELETE', `/api/jobs/${id}/edits-reset`),
  // MediaInfo's text report of one of the job's files (no path: the source); parsed on request
  mediainfo: (id: string, path?: string) =>
    get<{ path: string; text: string }>(`/api/jobs/${id}/mediainfo${path ? `?${new URLSearchParams({ path })}` : ''}`),
  // A subtitle track's cues (an MKV track read through its index, kept by the server), each image on request
  subtitlePreview: (id: string, key: string) =>
    get<SubtitlePreview>(`/api/jobs/${id}/subtitle-preview?${new URLSearchParams({ key })}`),
  subtitleImage: (id: string, key: string, n: number) =>
    `/api/jobs/${id}/subtitle-preview/image?${new URLSearchParams({ key, n: String(n) })}`,
  // An MKV track next to the source as mkvextract writes it (.sup, .idx + .sub, .srt, .ass, .ssa); forced: an
  // image track's forced captions alone ("..._forced.sup"); folder: another folder to write them in
  saveSubtitles: (id: string, key: string, forced = false, folder: string | null = null) =>
    post<{ paths: string[]; bytes: number; written: boolean }>(`/api/jobs/${id}/subtitle-preview/save`, {
      key,
      forced,
      folder,
    }),
  steps: (id: string) => get<StepOutput[]>(`/api/jobs/${id}/steps`),
  logSnapshot: (id: string) =>
    get<{ seq: number; steps: StepOutput[]; lines: string[] }>(`/api/jobs/${id}/log-snapshot`),

  queue: () => get<QueueState>('/api/queue'),
  // reuse: per job, the offered sections to keep (the others are made again); jobs left out reuse as always
  start: (ids?: string[], reuse?: Record<string, string[]>) =>
    post<QueueState>('/api/queue/start', { ...(ids ? { ids } : {}), ...(reuse ? { reuse } : {}) }),
  reuse: (ids?: string[]) => post<{ jobs: ReuseJob[] }>('/api/queue/reuse', ids ? { ids } : {}),
  enqueue: (ids: string[], reuse?: Record<string, string[]>) =>
    post<QueueState & { enqueued: string[] }>('/api/queue/enqueue', { ids, ...(reuse ? { reuse } : {}) }),
  dequeue: (ids: string[]) => post<QueueState>('/api/queue/dequeue', { ids }),
  // Start at: epoch seconds, or null to take it back
  schedule: (at: number | null) => post<QueueState>('/api/queue/schedule', { at }),
  idleStart: (rule: IdleStart) => post<QueueState>('/api/queue/idle-start', rule),
  dismissMissedStart: () => post<QueueState>('/api/queue/schedule/dismiss-missed'),
  stop: () => post<QueueState>('/api/queue/stop'),
  cancel: () => post<QueueState>('/api/queue/cancel'),
  cancelJob: (id: string) => post<QueueState>(`/api/queue/cancel/${encodeURIComponent(id)}`),
  pause: () => post<QueueState>('/api/queue/pause'),
  // stop the jobs (default: the running one) once the video's pass 1 is done, or take that back; set: the ones it applied to
  pauseAfterPass1: (on: boolean, ids?: string[]) =>
    post<QueueState & { set: string[] }>('/api/queue/pause-after-pass1', { on, ...(ids ? { ids } : {}) }),
  resume: () => post<QueueState>('/api/queue/resume'),
  // the running job's and the index lane's tools, for the rest of their run; null = the Settings'
  priority: (priority: Priority | null) => post<QueueState>('/api/queue/priority', { priority }),
  index: (ids: string[], first = false) => post<QueueState & { taken: string[] }>('/api/queue/index', { ids, first }),
  stopIndex: (ids?: string[]) => post<QueueState>('/api/queue/index/stop', ids ? { ids } : {}),
  // A test encode of percent of the job's video, first in the index lane (stopIndex cancels it)
  sample: (id: string, percent: number) => post<QueueState & { taken: boolean }>('/api/queue/sample', { id, percent }),
  // A CRF search on that test encode: the highest CRF whose metric reaches target
  search: (
    id: string,
    percent: number,
    metric: SearchMetric,
    target: number,
    also: Partial<Record<SearchMetric, number>> = {},
  ) => post<QueueState & { taken: boolean }>('/api/queue/search', { id, percent, metric, target, also }),
  // The settings optimizer for that target: budget encodes at most; psy: the settings that keep grain too
  optimize: (
    id: string,
    percent: number,
    metric: SearchMetric,
    target: number,
    also: Partial<Record<SearchMetric, number>>,
    budget: number,
    psy: boolean,
  ) => post<QueueState & { taken: boolean }>('/api/queue/optimize', { id, percent, metric, target, also, budget, psy }),

  clipInfo: (id: string, stage: PreviewStage) => get<ClipInfo>(`/api/jobs/${id}/video/info?stage=${stage}`),
  frameUrl: (id: string, n: number, stage: PreviewStage, version: number, fmt: 'jpeg' | 'png' = 'jpeg') =>
    `/api/jobs/${id}/video/frame?n=${n}&stage=${stage}&fmt=${fmt}&v=${version}`,
  // origin: where the crop came from (a Dolby Vision source's RPU L5, or the detected borders)
  autocrop: (id: string, samples = 20) =>
    post<Crop & { origin: string }>(`/api/jobs/${id}/video/autocrop?samples=${samples}`),
  script: (id: string) => get<ScriptParts>(`/api/jobs/${id}/video/script`),
  checkScript: (id: string) => get<ScriptCheck>(`/api/jobs/${id}/video/check`),

  // Tools › Batch extract: what each MKV holds (a folder: its MKVs), then one batch at a time beside the queue
  extractIdentify: (paths: string[]) =>
    post<{ files: ExtractSource[]; left: { path: string; reason: string }[] }>('/api/tools/extract/identify', {
      paths,
    }),
  extractState: () => get<ExtractState>('/api/tools/extract'),
  extractRun: (body: {
    files: { path: string; keys: string[] }[]
    folder: string | null
    chapters: 'xml' | 'ogm'
    overwrite: boolean
  }) => post<ExtractState>('/api/tools/extract/run', body),
  extractCancel: () => post<ExtractState>('/api/tools/extract/cancel'),

  // Tools › Batch index: the sources the paths name (a folder: its sources and its subfolders'), each with the
  // source filters it has an index for; then one batch at a time beside the queue
  indexList: (paths: string[]) =>
    post<{ files: IndexSource[]; left: { path: string; reason: string }[] }>('/api/tools/index/list', { paths }),
  indexState: () => get<IndexState>('/api/tools/index'),
  indexRun: (body: { paths: string[]; filters: SourceFilter[]; replace: boolean }) =>
    post<IndexState>('/api/tools/index/run', body),
  indexCancel: () => post<IndexState>('/api/tools/index/cancel'),
  indexDrop: (path: string) => post<IndexState>('/api/tools/index/drop', { path }),

  // Tools › Header edit: each MKV's title and tracks; one file's changes written in place (mkvpropedit)
  headerRead: (paths: string[]) =>
    post<{ files: HeaderFile[]; left: { path: string; reason: string }[] }>('/api/tools/header/read', { paths }),
  headerWrite: (change: HeaderChange) => post<HeaderFile>('/api/tools/header/write', change),
}
