// Shapes of the VideoForge API (src/videoforge/server/views.py and the core dataclasses).
import type { AppearanceSettings } from './appearance.ts'

export type Status =
  | 'probing'
  | 'error'
  | 'cropping'
  | 'indexing' // the index lane is on it
  | 'sampling' // the index lane runs its test encode (indexed: the preview opens)
  | 'scanning' // the index lane runs its field scan (indexed: the preview opens, and the job can be edited)
  | 'index-queued' // waiting in the index lane
  | 'ready'
  | 'warn'
  | 'blocked'
  | 'queued'
  | 'running'
  | 'done'
  | 'invalid'
  | 'failed'
  | 'skipped'
  | 'cancelled'
  | 'paused' // stopped after pass 1 on purpose: Run goes on with pass 2

export interface Crop {
  left: number
  top: number
  right: number
  bottom: number
}

export interface Resize {
  width: number
  height: number // with keep_ar, fitted to the job's source and crop (the server fits it on every change)
  kernel: string
  keep_ar: boolean // the height follows the width, keeping the display aspect ratio
  mod: number // both sides a multiple of it
  args?: string // more arguments for the core.resize call: "src_top=1, src_height=1606" (resizeArgs)
}

export type SourceFilter = 'bestsource' | 'lsmash' | 'ffms2'
// The source filter menu: FFMS2 (the default) first.
export const SOURCE_FILTERS: { id: SourceFilter; label: string; title: string }[] = [
  { id: 'ffms2', label: 'FFMS2', title: 'Quick to index; the default' },
  {
    id: 'bestsource',
    label: 'BestSource (exact seeking)',
    title: 'Frame-exact seeking; the first index decodes the whole video',
  },
  { id: 'lsmash', label: 'L-SMASH Works', title: 'Quick to index' },
]

// Where a filter goes in the chain, in chain order (core.video.settings.FilterCategory).
export const FILTER_CATEGORIES = [
  { id: 'field', label: 'Field', title: 'IVTC, deinterlacing (before the crop, so it keeps the fields)' },
  { id: 'crop', label: 'Crop', title: '' },
  { id: 'subtitle', label: 'Subtitle', title: 'Burning subtitles in (after the crop)' },
  { id: 'restoration', label: 'Restoration', title: 'Dirty lines, deblocking, dehaloing' },
  { id: 'noise', label: 'Noise', title: 'Denoising' },
  { id: 'line', label: 'Line', title: 'Anti-aliasing, sharpening' },
  { id: 'resize', label: 'Resize', title: '' },
  { id: 'deband', label: 'Deband', title: 'Smoothing banding' },
  { id: 'grain', label: 'Grain', title: 'Adding grain' },
  { id: 'custom', label: 'Custom', title: 'Your own lines' },
] as const
export type FilterCategory = (typeof FILTER_CATEGORIES)[number]['id']

export interface FilterStep {
  category: FilterCategory
  name: string
  script: string // lines on `clip`; empty for the crop and resize steps (made from crop and resize)
  enabled: boolean
}

// A built-in filter (core.video.filters): a family's presets are its variants (strengths, widths).
export interface FilterPreset {
  category: FilterCategory
  family: string // the menu's label
  variant: string // its button ('' for a filter with just the one)
  name: string // the step's name: family and variant
  fill_in: boolean // added with its lines open, to type values in (an Empty variant, Custom)
  script: string
  description: string
}

export interface VideoSettings {
  source_filter: SourceFilter
  crop: Crop
  resize: Resize | null
  filters: FilterStep[] // in order; always one crop and one resize step
  custom: string | null
  pulldown: boolean // the source's pulldown flags applied (BestSource or L-SMASH; FFMS2 can't)
}

export type EncoderName = 'x264' | 'x265' | 'vp8' | 'vp9' | 'svtav1' | 'svtav1hdr'
export const ENCODERS: [EncoderName, string][] = [
  ['x264', 'x264'],
  ['x265', 'x265'],
  ['vp8', 'VP8'],
  ['vp9', 'VP9'],
  ['svtav1', 'SVT-AV1'],
  ['svtav1hdr', 'SVT-AV1-HDR'],
]
export type RateControl = 'crf' | 'abr' | '2pass'

export interface EncoderSettings {
  encoder: EncoderName
  rate_control: RateControl
  crf: number
  bitrate_kbps: number
  target_mb: number | null // 2-pass: the output's size in MB (decimal), which sets the bitrate instead
  preset: string // VP8 / VP9: ffmpeg's -cpu-used (0 slowest); SVT-AV1: --preset (-1 to 13, 13 fastest)
  tune: string // x264 / x265; SVT-AV1: --tune's number
  depth: number
  options: Record<string, string>
  extra: string
  source_color: boolean // tag the encode with the source's colour description (and HDR10 metadata on x265 / SVT-AV1)
  color_override: boolean // the options' colour flags win over the source's (off: the source's do, as StaxRip)
  hdr10plus: boolean // carry a source's HDR10+ metadata into an x265 encode
  dolby_vision: boolean // carry a source's Dolby Vision (as profile 8.1) into an x265 encode
}

// The source's colour description in x264 / x265's names ('' / 0 / null: not given)
export interface VideoColor {
  primaries: string
  transfer: string
  matrix: string
  range: string
  chroma_loc: number | null
  master_display: string
  max_cll: number
  max_fall: number
}

// The source's dynamic HDR metadata beyond HDR10 (0 / '': none)
export interface VideoHdr {
  dv_profile: number // Dolby Vision profile: 5, 7, 8
  dv_compat: number | null // its base layer's compatibility id (7.6 -> 6)
  dv_level: number
  dv_layers: string // 'BL+FEL+RPU', 'BL+MEL+RPU' (MediaInfo 26.12+), 'BL+EL+RPU' (older), 'BL+RPU'
  dv_el: string // a profile 7 enhancement layer: 'FEL' or 'MEL' ('' = none, or not read)
  dv_stream: number // the video stream holding the RPU and enhancement layer: 1 for a UHD Blu-ray M2TS, else 0
  hdr10plus: boolean
}

export interface Progress {
  step: string
  index: number
  total: number
  fraction: number
  overall: number
  reused: boolean
  fps: number | null // the step's encoder (or vspipe), when it prints one
  eta: number | null // seconds left in the step, by the encoder's own count
  elapsed: number // seconds since the run started
  left: number | null // the job's seconds left, guessed from how fast it went so far
  transfer?: { direction: 'download' | 'upload'; done: number; total: number; speed: number } // a node's files, in bytes
}

export type NodeAccess = 'same' | 'mapped' | 'transfer'
export type NodeRule = { hub: string; node: string } // a folder here, and the same one as the node sees it

// The jobs set to any machine that a machine runs. encoders: null for any, else encoder names and 'remux'; "" is no limit
export type Takes = { encoders: string[] | null; min_resolution: string; max_resolution: string }

// A machine jobs run on: this one (`local`), or a node that connects to it.
export interface Machine {
  id: string
  name: string
  local: boolean
  enabled: boolean
  takes: Takes
  online: boolean
  problem: string // why its last try to connect was refused
  seen: number | null
  tag: string
  access: NodeAccess
  rules: NodeRule[]
  concurrency: NonNullable<ConfigState['concurrency']> | null // this machine's are Settings'
  cache_gb: number
  version: string | null
  windows: boolean | null // null: it never connected
  work_root: string | null
  rule_sets: { id: string; version: string; problem: string }[] // problem: it isn't the one this machine has
  tools: Record<string, string> // the ones it found, with their version once it's read
}

// How busy a machine is.
export interface MachineUsage {
  cpu: number | null // percent, of all its cores; null: not measured yet
  ram_used: number // bytes
  ram_total: number
  temperature: number | null // the CPU's, in °C; null: its system doesn't tell it
}

export interface NodesState {
  nodes: Machine[] // in the order they take jobs
  default: string // where new jobs run, "" for any
}

export interface JobSummary {
  id: string
  name: string
  label: string // tells jobs on one source apart (spec.label)
  group: string | null // the queue group it's shown in (a batch shown together, e.g. a season)
  group_name: string
  source: string
  rule_set: string
  status: Status
  pause_after_pass1: boolean // stop once the video's pass 1 is done (a 2-pass encode)
  two_pass?: boolean
  past_pass1?: boolean // running and its pass 1 is done: too late to pause after it
  progress: Progress | null
  node?: string // the machine it's to run on, "" for any
  on_node?: string | null // the node it runs on now; null: this machine, or not running
  ran_on?: string // the node its last run was on, by name
  offline?: boolean // running on a node that's away: it goes on there
  local_problem?: string // why only a node can run it
  issue: string
  issue_counts: { block: number; warn: number } // its errors and warnings (the Issues tab lists them)
  output: string | null
  encoder: string
  crop: Crop | null // null with a custom script body or a reused encode
  custom_script: boolean
  indexed: boolean // the source index is in the work folder: the video opens at once
  index_error: string // the last batch index failed: why
  index_held: boolean // waiting in the index lane while an encode reads its disk
  index_wait_reason?: string
  sample_waiting: boolean // in the index lane for a test encode
  crop_error?: string // the last auto crop in the index lane failed: why
  queue_after_crop?: boolean // queued with its auto crop pending: queued once the lane has cropped it
  sample_error: string // the last test encode failed: why
  searching: boolean // the index lane's test encode for the job is a CRF search
  search_error: string // the last CRF search failed: why
  optimizing: boolean // ... or the settings optimizer
  optimize_error: string
  audio: string[]
  subs: number
  // the source at a glance (null before the probe); hdr: "DV 7.6 FEL", "HDR10+", "HDR10", "HLG"
  source_facts: { resolution: string; duration_ms: number | null; hdr: string[]; interlaced: boolean } | null
}

export type Severity = 'info' | 'warn' | 'block'

export interface Issue {
  severity: Severity
  code: string
  message: string
  // A job's issues only: where it's fixed (a job tab's id, or 'tools' for Settings › Tools); null: no one place
  tab?: string | null
}

export type AudioAction =
  | 'copy'
  | 'ddp'
  | 'dd'
  | 'atmos'
  | 'aac'
  | 'flac'
  | 'opus'
  | 'opusenc'
  | 'aac_ffmpeg'
  | 'ac3'
  | 'eac3'
  | 'mp3'
  | 'vorbis'
  | `custom:${string}` // a custom audio encoder (Settings › Presets), by its id

// A setting of a custom audio encoder, filled in as %opt:<key>%.
export interface CustomAudioOption {
  key: string
  label: string
  default: string
  choices: string[] // a pick list when not empty; free text otherwise
  help: string
}

// The user's own audio encoder: command templates with %macros% (core.custom_audio).
export interface CustomAudioEncoder {
  id: string
  label: string
  codec: string
  suffix: string
  commands: string[] // 1, or 2 piped
  layouts: string[]
  bitrate: number | null // the default kb/s; null: it takes no bitrate
  bitrate_min: number
  bitrate_max: number
  options: CustomAudioOption[]
  normalize: boolean
  filter: string // its own ffmpeg filter (macros allowed), last in %filters%
}

export interface AudioMacro {
  token: string // e.g. %source%
  help: string
  list: boolean // a whole argument, which becomes 0..n arguments
  value: string | null // the same for every job (a tool's path, a folder); null: it depends on the job
}

// The layouts and bitrates an audio encode takes (or one of its modes does).
export interface AudioEncodeLimits {
  layouts: string[]
  bitrates: Record<string, number> | null // default kb/s by channels; null = lossless (no bitrate)
  bitrate_choices: number[] // only these, when not empty
  bitrate_range: [number, number] | null
  per_channel_max: number | null
  layout_rates: Record<string, number[]> // only these kb/s at a layout (DEE's rates); a layout not in it: any
}

// An option value that changes what an encode takes (DDP's Blu-ray mode, the 7.1 Atmos modes).
export interface AudioEncodeMode extends AudioEncodeLimits {
  key: string
  value: string
}

// One audio encode as the server describes it (core.execute.audio.ENCODES).
export interface AudioEncodeInfo extends AudioEncodeLimits {
  id: Exclude<AudioAction, 'copy'>
  label: string
  codec: string
  vbr_default: boolean // no bitrate = the encoder's quality VBR
  default_max: string | null
  adds_no_speakers: boolean // codes the source's own speakers: no center or LFE it lacks (DD's and DDP's 5.0 -> 5.1 aside)
  upmixes_50: boolean // may make 5.1 from 5.0, 6.0 or 7.0 (a silent LFE added; DD and DDP)
  modes: AudioEncodeMode[]
  missing: string[] // tools it lacks ([] = it can run)
  options: EncodeOptionInfo[]
}

// One setting of an encode: a pick list (choices), a number (range, by step), or free text.
export interface EncodeOptionInfo {
  key: string
  label: string
  default: string
  help: string
  choices: { value: string; label: string }[]
  range: [number, number] | null
  step: number
  when: { key: string; value: string } | null // used (and shown) only while that option has that value
}

export interface TrackOverride {
  exclude: boolean | null
  language: string | null
  title: string | null
  flags: Record<string, boolean>
  // Audio, for rule sets with the track editor (null = the rule set's choice / the default)
  action: AudioAction | null
  bitrate_kbps: number | null
  layout: string | null // "2.0", "5.1", ...
  options: Record<string, string> // the encode's own settings (AudioEncodeInfo.options keys)
  burn?: boolean | null // subtitles: burned into the video instead of muxed (one per job)
  sync_ms?: number | null // audio: + later, - earlier, on top of the track's own delay (applied at the mux)
}

// Reusable compression settings and an optional custom output title.
export type AudioPresetSettings = {
  title?: string | null
  action: AudioAction
  layout: string | null
  bitrate_kbps: number | null
  options: Record<string, string>
}

export interface Overrides {
  original_language: string | null
  audio_track_ids: number[] | null
  tracks: Record<string, TrackOverride>
  order: string[] | null // track keys in output order (rule sets that let the user reorder)
  copies: string[] // more output tracks from an audio track: "<track key>+<n>"
}

// What a template set for one kind of track (src/videoforge/core/models.py TemplateChoice).
export interface TemplateChoice {
  tracks: Record<string, TrackOverride> // each track it decided; an empty one = as the rule set has it
  copies: string[]
  order: string[] | null
}

export interface JobInputs {
  source: string
  encode: string | null
  encode_track_id?: number | null
  subtitles: string[]
  subtitle_languages?: Record<string, string>
  chapters: string | null
  encode_state: string
  audio: string[]
}

export const VIDEO_REUSE_CONTAINERS = ['.mkv', '.mp4', '.m4v']

export interface ReusableVideoTrack {
  id: number
  codec: string
  dimensions: string
  title: string
}

export interface JobSpec {
  inputs: JobInputs
  rule_set: string
  overrides: Overrides
  video: VideoSettings
  encoder: EncoderSettings
  qpf: boolean
  output_dir: string | null
  output_policy: 'stop' | 'skip' | 'rename' | 'replace'
  mux: MuxSettings
  autocrop: boolean // the crop is detected once the source can be read (a template's auto crop)
  autofield?: boolean // the Field step is set from the source's field scan once there is one (Field: Auto)
  audio_template: TemplateAudio | null // a template's audio, waiting for the source's tracks
  subs_template: TemplateSubs | null // ... and its subtitle rules
  audio_from_template: TemplateChoice | null // what the last template set for the audio
  subs_from_template: TemplateChoice | null // ... and for the subtitles
  output_name: string // the output's file name without its extension; '' = the rule set's (the source's)
  label: string // tells runs of one source apart (e.g. "dubbed"): added to the output name, in the job record
  id: string
}

// The job's muxer: container ('' = the rule set's), extra arguments and MKV PGS compression; and the output's
// naming (core/naming.py): a name template, whether it names the file and the MKV title, a suffix before the extension.
export interface MuxSettings {
  container: string
  extra: string
  extra_container?: string | null // the container when extra last changed (the server sets it); null: from before
  pgs_zlib: boolean
  name_template: string // '' = the default template (NameTokens.default_template)
  template_file_name: boolean // the file is named from the template (a name typed for the job still wins)
  template_title: boolean // an MKV's segment title is the template's name
  name_suffix: string // before the extension, after the label: <name>.<label>.<suffix>.mkv
}

// Settings' word, per rule set, on the name template's switches: 'template' = as each template says.
export type NameUse = 'template' | 'on' | 'off'
export interface NamePolicy {
  file_name: NameUse
  title: NameUse
}

// The name template's tokens (GET /api/name-tokens).
export interface NameTokens {
  default_template: string
  tokens: { name: string; description: string }[]
  filters: string[]
}

export interface AudioTrack {
  key: string
  id: number
  index: number
  codec: string
  layout: string
  language: string
  title: string
  default: boolean
  forced: boolean
  hearing_impaired: boolean
  visual_impaired: boolean // audio description
  commentary: boolean
  original: boolean
  atmos: boolean
  dtsx: boolean
  bitrate_kbps: number | null
  delay_ms: number
  format_name: string
  commercial_name?: string // what the format is sold as ("DTS-HD Master Audio")
  detected: Record<string, boolean>
  external_path?: string | null // an added audio file (id and index are that file's)
  sample_rate: number | null // Hz
  bit_depth: number | null // lossless only
  size_bytes: number | null
  duration_ms: number | null
  copy: number // 1, 2, ...: another output track from the same source track
  auto?: TrackAuto
}

export interface SubTrack {
  key: string
  id: number
  index: number
  format: string
  language: string
  title: string
  default: boolean
  forced: boolean
  hearing_impaired: boolean
  visual_impaired: boolean // audio description
  commentary: boolean
  original: boolean
  element_count: number | null
  external_path: string | null
  // a file extracted from the source ("_trackN_"): the source track's id whose title and flags it took
  title_from?: number | null
  detected: Record<string, boolean>
  auto?: TrackAuto
}

// A subtitle track's cues for the preview (GET /api/jobs/{id}/subtitle-preview): an image track's (PGS, VobSub)
// each have a box and an image at .../image?key=&n= (their index here); a text track's (SRT, ASS) their text.
export interface SubtitleCue {
  start_ms: number
  end_ms: number | null // null: shown until the next one (the track's last)
  forced: boolean
  box?: { x: number; y: number; width: number; height: number } // on the canvas
  text?: string
  style?: string // an ASS line's style (and actor)
}

export interface SubtitlePreview {
  key: string
  format: 'pgs' | 'vobsub' | 'srt' | 'ass'
  kind: 'image' | 'text'
  path: string
  number: number | null // the MKV track number; null for an added file
  packets: number // display sets, SPU packets or events
  forced: number
  canvas: { width: number; height: number } // the picture an image's box is on
  bytes_read: number
  file_bytes: number
  seconds: number
  save_bytes: number
  save_paths: string[] // what Save writes (gMKVExtract's names next to the source); none for an added file
  saved: boolean
  // An image track with both forced and other captions: Save forced writes the forced ones alone ("_forced")
  forced_save_bytes: number
  forced_save_paths: string[]
  forced_saved: boolean
  cues: SubtitleCue[]
}

// A track as the rule set has it with no hand edit (track editor rule sets): the editor starts from these
// values and saves only what differs. Not kept: the rule set's own choice leaves it out.
export interface TrackAuto {
  kept: boolean
  title?: string
  language?: string
  action?: AudioAction // audio only, as are layout and bitrate
  layout?: string
  bitrate_kbps?: number | null
  default?: boolean // the Default flag as the rule set plans it
}

export interface PlannedAudio {
  source: Omit<AudioTrack, 'key' | 'detected'>
  action: string
  out_codec: string
  out_layout: string
  out_atmos: boolean
  bitrate_kbps: number | null
  upmix_50: boolean
  language: string
  title: string
  default: boolean
  forced: boolean
  hearing_impaired: boolean
  visual_impaired: boolean // audio description
  commentary: boolean
  original: boolean
  options: Record<string, string> // the encode's settings, defaults filled in
  sync_ms?: number // the override's sync correction
}

export interface PlannedSub {
  source: Omit<SubTrack, 'key' | 'detected'>
  slot: string // the rule set's category; '' when it has none
  language: string
  title: string
  default: boolean
  forced: boolean
  hearing_impaired: boolean
  visual_impaired: boolean // audio description
  commentary: boolean
  original: boolean
}

export interface Plan {
  encode_path: string | null
  resolution: string // a rule set's size class ("1080p") or a plain size ("1920x1080")
  original_language: string
  chapters_path: string | null
  audio: PlannedAudio[]
  subs: PlannedSub[]
  burn: Omit<SubTrack, 'key' | 'detected'> | null // the subtitle track burned into the video, not muxed
  issues: Issue[]
  rule_set: string
}

export interface Tracks {
  video: {
    width: number
    height: number
    start_ms: number
    default_duration_ns: number | null
    sar_num: number // the pixel aspect ratio (not 1:1 on an anamorphic source)
    sar_den: number
    vfr?: boolean // a variable frame rate: an MKV keeps the source's timestamps
    scan_type?: string // MediaInfo's: Progressive, Interlaced, MBAFF, PAFF; absent or '' = not read
    scan_order?: string // TFF, BFF, 2:3 Pulldown, ...
    format?: string // MediaInfo's: AVC, HEVC, AV1, ...; absent or '' = not read
    size_bytes?: number | null // its stream's; absent or null = not known
    color: VideoColor
    hdr?: VideoHdr // absent on a job probed before it was read
  } | null
  audio: AudioTrack[]
  subs: SubTrack[]
  has_chapters: boolean
  count: number
}

export interface StepRecord {
  id: string
  fingerprint: string
  outputs: string[]
  seconds: number
}

// What the last run that wrote the output made, taken as it ended (JobState.made)
export interface RunMade {
  output_bytes: number
  source_bytes: number | null
  seconds: number // the run's wall time
  reused: number // steps it took from an earlier run
  kbps: number | null // the output's overall bitrate (null without the source's duration)
}

export interface JobDetail extends JobSummary {
  spec: JobSpec
  issues: Issue[]
  edits_reset?: string[] // the steps whose command edit the job's settings dropped (absent from an older server)
  steps: Record<string, StepRecord>
  made: RunMade | null // null until a run wrote the output, and while the job isn't done or invalid
  plan: Plan | null
  tracks: Tracks | null
  output_name: string | null // the file the run will write (null until planned)
  output_title: string | null // the MKV segment title from the name template (null when it gives none)
  color_args: string[] | null // the source's colour flags for this encoder (null until probed)
  target: SizeBudget | null // where a 2-pass target size goes (null without one, or until planned)
  sample: SampleResult | null // the last test encode (core/pipeline/sample.py)
  search: SearchResult | null // the last CRF search, or the one running (core/pipeline/crfsearch.py)
  optimized?: OptimizeResult | null // the last settings optimizer, or the one running (core/pipeline/optimize.py)
  compare: { encode: boolean; sample: boolean; filters: boolean } // what the Video tab can compare the script's frames with (filters: without them)
  field_scan?: FieldScanView | null // the source's field scan (lib/fieldScan.ts); null when it gets none
}

// A test encode: the job's script and encoder on `length` frames of every `cycle` (POST /api/queue/sample)
export interface SampleResult {
  percent: number
  cycle: number
  length: number
  frames: number // the sample's
  total_frames: number // the script's
  fps: number | null
  bytes: number // the encoded stream's
  seconds: number // the encode took
  encoder: string // the rate it ran at: "x265 CRF 18", "x264 8000 kb/s" (a 2-pass job's at its bitrate)
  finished: string // ISO time
  kbps: number | null
  estimate_mb: number | null // the whole video's encode, decimal MB, no container overhead
  estimate_seconds: number | null // the whole video's encode time at the sample's pace (one pass)
  encode_fps: number | null
  // Its quality against the encoder's input, when Settings' quality score was on (core/video/metrics.py)
  ssimulacra2: number | null // the frames' mean: 100 identical, ~90 visually lossless, ~70 high quality
  ssimulacra2_p5: number | null // 5% of the frames score below it
  xpsnr: number | null // luma, dB; null for RGB or an odd size
  cvvdp?: number | null // JOD, the mean of the sample's blocks: 10 identical; null without a GPU for it
  cvvdp_worst?: number | null // the worst block's
  cvvdp_error?: string // why there's none, when it was tried
  screen?: CvvdpScreen // what CVVDP looked at it on
  current: boolean // made with the job's script and encoder settings as they are now
  file: string // its MKV
}

export const SAMPLE_PERCENTS = [1, 2, 5, 10] as const
export const QUICK_SAMPLE = 0 // a search's: a few scenes, as many for any length (sample.QUICK)

// What a CRF search's tries are scored by (core/video/metrics.py)
// The GPU quality scores measure CVVDP on, or '' and why not, and the ones to pick from
export type CvvdpScreen = 'monitor' | 'tv' // what CVVDP looks at the picture on (metrics.Screen)

export interface CvvdpGpus {
  gpu: string
  error: string
  gpus: { name: string; software: boolean }[] // software: it's the CPU
  screen?: CvvdpScreen
}

export type SearchMetric = 'ssimulacra2' | 'ssimulacra2_p5' | 'xpsnr' | 'cvvdp' | 'cvvdp_worst'

// One CRF a search encoded the sample at, and its scores
export interface SearchTry {
  crf: number
  bytes: number
  seconds: number
  kbps: number | null
  estimate_mb: number | null // the whole video's at kbps, decimal MB
  ssimulacra2: number
  ssimulacra2_p5: number
  xpsnr: number | null
  cvvdp?: number | null
  cvvdp_worst?: number | null
}

// What a CRF search or the settings optimizer is asked for (lib/searchGoal)
export interface SearchAsked {
  percent: number
  metric: SearchMetric
  target: number
  also: Partial<Record<SearchMetric, number>>
  scenes: number // a Quick sample's
  verify: boolean // check on scenes the tries didn't see
}

// How the settings optimizer looks for it
export interface OptimizeAsked {
  budget: number // encodes at most
  min_saving: number // percent a change has to save
  sure: number // percent: how sure the result has to be to save anything; 0: don't ask
  combos: number // tries at settings that nearly saved enough, together or again
  grain: number // percent of the grain that may be lost; 0: don't look
  settings: string[] // the ones to try
}

// The settings optimizer: one setting changed at a time, compared at the same score (POST /api/queue/optimize)
export interface OptimizeVariant {
  label: string // "aq-mode 3"
  options: Record<string, string>
  result: SearchTry
  gain: number // against the best so far, both at the target; 0.03: 3% smaller
  kept: boolean
  least?: number | null // the gain it has for sure (90%, or what was asked for); null: not known
  grain?: number | null // of what the job's settings keep: 0.96 is 96%; null: can't be measured
  grainless?: boolean // it saved enough, but lost too much of it
}

// One encode of the run, whatever it was for (core/pipeline/optimize.py Measurement)
export interface OptimizeMeasurement {
  phase: 'baseline' | 'variant' | 'finalist'
  label: string // a variant's: "aq-mode 3"
  options: Record<string, string>
  result: SearchTry
  passed: boolean // it reaches the target
  check: boolean // on scenes the tries didn't see
  decision: '' | 'kept' | 'not-kept' | 'grain-loss' | 'retune' // a variant's; retune: tried again at another CRF
  gain?: number | null // these as OptimizeVariant's
  least?: number | null
  grain?: number | null
}

export interface OptimizeResult {
  percent: number
  metric: SearchMetric
  target: number
  also: Partial<Record<SearchMetric, number>>
  budget: number
  gain: number // what a change had to save: 0.01 is 1%
  sure?: number // how sure the result had to be to save anything: 0.9 is 90%; 0: not asked for
  settings: string[] // the ones it could try
  encoder: string
  frames: number // the sample's
  total_frames: number
  started: string // ISO time
  baseline: SearchTry | null // the job's settings at the CRF they need
  variants: OptimizeVariant[]
  measurements?: OptimizeMeasurement[] // every encode, in order; none from a run before they were kept
  screen?: CvvdpScreen
  skipped: string[] // settings the extra arguments set
  done: boolean
  changes: Record<string, string> // the winner's settings that differ: new value
  was: Record<string, string>
  options: Record<string, string> | null // for the job's encoder; null: keep what it has
  crf: number | null
  winner: SearchTry | null
  saving: number | null // 0.03: 3% smaller; null: nothing was kept
  least?: number | null // the saving it has for sure
  grain?: number | null // as a variant's
  grain_loss?: number // how much of it may be lost: 0.05 is 5%; 0: not looked at
  grainy?: boolean | null // false: too little to measure it on
  unseen: boolean // the saving is on scenes no try saw
  checked: boolean | null // the winner reaches the target there
  current: boolean // the job is as it was for it, or has its settings
}

// A CRF search: the test encode at several CRFs, for the highest whose metric reaches target (POST /api/queue/search)
export interface SearchResult {
  percent: number
  metric: SearchMetric
  target: number
  start: number // the job's CRF when it began
  encoder: string
  frames: number // the sample's
  total_frames: number
  started: string // ISO time
  tries: SearchTry[] // in the order tried
  done: boolean // false while it runs, or after it failed or was stopped
  crf: number | null // the highest CRF that reached the target, or the last one checked; null when none did
  exact: boolean // the CRF above it was tried and fell short
  also?: Partial<Record<SearchMetric, number>> // other scores' minimums
  step?: number // between the CRFs it tries: 0.5, or 1 (VP8, VP9, a search from before half ones)
  checks?: SearchTry[] // the CRF found, and lower ones when it fell short, on scenes the tries didn't see
  checked?: boolean | null // crf reached everything there too; null: not checked (too short a video)
  check_frames?: number // a check's
  screen?: CvvdpScreen
  current: boolean // the job's script and encoder settings, but its CRF, are as they were
}

// The preview's clips: the crop view and the output; to compare encoder input and output, the output and the
// encode a done run wrote, or a test encode's script and its encode (numbered by the sample's frames); to compare
// the filters' work, the output without its filters (unfiltered) and the output.
export type PreviewStage = 'crop' | 'output' | 'unfiltered' | 'encode' | 'sample-in' | 'sample'

// A target size's bytes: the video gets what the rest leaves (core/video/target.py)
export interface SizeBudget {
  target: number
  seconds: number
  audio: number
  subs: number
  attachments: number
  metadata: number // HDR10+ / Dolby Vision
  overhead: number
  unknown: string[] // tracks whose size isn't known (counted as nothing)
  video: number
  kbps: number
}

export interface ClipInfo {
  frames: number
  width: number
  height: number
  fps_num: number
  fps_den: number
  format: string
  bits: number
  fps: number
  length_warning?: string // the output's length isn't the source's: its audio, subtitles and chapters would be out of step
}

// The job's script: head and tail are generated, body is the editable part (line numbers run head -> tail).
export interface ScriptParts {
  script: string
  head: string[]
  body: string[]
  tail: string[]
  custom: boolean
}

export type ScriptCheck =
  { ok: true; info: ClipInfo } | { ok: false; error: string; line: number | null; hint?: string } // hint: a missing plugin, in plain words

export interface TrackProperty {
  key: string
  label: string
  kind: 'audio' | 'sub'
  help: string
}

export interface RuleSet {
  id: string
  name: string
  container: string
  containers: ContainerInfo[] // the rule set's own first; a job may pick any of them
  external_subtitles: boolean
  track_properties: TrackProperty[]
  track_editor: boolean // follows the user's track order, titles and audio encodes
  picks_tracks?: boolean // its own rules pick the tracks: Settings' default subtitle rules don't apply
  defaults: { video: VideoSettings; encoder: EncoderSettings; template: Template }
  default: boolean
  naming?: NamePolicy // Settings' word on the name template's switches for its jobs (absent: as templates say)
}

// A profile: a whole configuration (Settings, templates, presets); one is active, the queue is shared.
export interface Profile {
  id: string
  name: string
}

export interface ProfileList {
  profiles: Profile[]
  active: string // the active profile's id
}

export interface ContainerInfo {
  id: string
  label: string
  extension: string
  tool: string
}

// A user preset (the built-in ones are each rule set's defaults and the encoder starters). Video presets have no crop.
export type VideoPresetData = Omit<VideoSettings, 'crop'>
export interface Preset<T> {
  name: string
  label?: string // encoder presets: display name, independent of storage identity
  group?: string[] // encoder presets: folders within the parent encoder
  data: T
}
// A job's whole run (src/videoforge/core/template.py). video.crop is used when crop_mode is 'fixed'.
export type CropMode = 'keep' | 'fixed' | 'auto'
// 'manual': the template's Field steps; 'auto': each source's field scan sets the Field step instead
export type FieldMode = 'manual' | 'auto'
export interface Template {
  video: VideoSettings
  encoder: EncoderSettings
  mux: MuxSettings
  qpf: boolean
  crop_mode: CropMode
  field_mode?: FieldMode // missing: 'manual'
  audio: TemplateAudio | null // null: the template leaves each job's audio alone
  subs?: TemplateSubs | null // null (or missing, from before subtitle rules): ... and its subtitles
  work_subfolder?: string
}
export interface TemplateBundle {
  format: 'videoforge.templates'
  version: 1
  templates: { name: string; data: Template }[]
}
export interface EncoderBundle {
  format: 'videoforge.encoders'
  version: 1
  encoders: { label: string; group: string[]; data: EncoderSettings }[]
}
export interface AudioBundle {
  format: 'videoforge.audio'
  version: 1
  audio: { label: string; group: string[]; data: AudioPresetSettings }[]
}
export interface ConfigurationBundle {
  format: 'videoforge.configuration'
  version: 1 | 2 | 3 | 4 | 5 | 6
  profile?: string | null // version 6: the exported profile's name
  application: Record<string, unknown> & { allow_commands: boolean }
  settings: Record<string, unknown> & {
    notifications: NotificationDestination[]
    actions: ActionSetting[]
    disabled_plugins: string[]
    plugin_settings?: Record<string, Record<string, unknown>>
  }
  folders: { output_dir: string; last_dir: string }
  presets: {
    template: Preset<Template>[]
    video: Preset<VideoPresetData>[]
    encoder: Preset<EncoderSettings>[]
    audio: Preset<AudioPresetSettings>[]
  }
  template_defaults: Record<string, string>
  subs_default?: TemplateSubs | null // version 3
}
export interface ConfigurationPreview {
  bundle: ConfigurationBundle
  counts: Record<PresetKind, number>
  profile_counts: Record<string, Record<PresetKind, number>> // each profile's, by id
  warnings: string[]
}
export interface PresetPack {
  format: 'videoforge.presets'
  version: 1
  presets: {
    template: { name: string; data: Template }[]
    video: { name: string; data: VideoPresetData }[]
    encoder: { label: string; group: string[]; data: EncoderSettings }[]
    audio: { label: string; group: string[]; data: AudioPresetSettings }[]
  }
}
// A preset a plugin ships (server/managed_presets.py): where it stands against the plugin's version.
export interface ManagedPreset {
  plugin: string
  kind: PresetKind
  key: string
  name: string // storage identity
  label: string // what to show
  group: string[]
  // replaced: deleted, and a preset of the user's own sits where it would go
  state: 'current' | 'edited' | 'removed' | 'replaced'
  retired: boolean // the plugin no longer ships it
  update_available: boolean // the plugin has a newer version, and this one was edited so it was kept
  replaced_by?: string | null // state replaced: the user's preset in its place (absent from older servers)
  shipping?: string | null // digest of the version the plugin ships now
  stale?: boolean // the preset in use isn't that version: edited with an update waiting, or replaced
}
export interface ManagedPresets {
  presets: ManagedPreset[]
  problems: string[] // plugin packs that couldn't be read
}
export interface PresetPackPreview {
  bundle: PresetPack
  names: Record<PresetKind, string[]>
  actions?: Record<PresetKind, ImportAction[]> // absent from a server before replacing imports
}
// What an import does with each entry: adds it, adds a numbered copy (its name is taken and Keep both is on,
// or it's a built-in's name), replaces the saved preset of its name, or leaves that one as it is (the same settings).
export type ImportAction = 'new' | 'copy' | 'replaced' | 'unchanged'
export interface ImportPlan {
  names: string[]
  actions?: ImportAction[]
}
// A template's audio (source tracks only), by position or by rules. Position: slot n is for the
// source's nth audio track (extra slots are ignored). Rules: each track takes the first rule it
// matches (empty lists and null = any; commentary/AD by flag or title); a first_only rule goes to the
// first match only. `others`: tracks past the slots / no rule matches. `extra` = more outputs.
export interface AudioSlot {
  track: TrackOverride
  extra: TrackOverride[]
}
export type AudioCodec =
  | 'aac'
  | 'ac3'
  | 'eac3'
  | 'truehd'
  | 'dts'
  | 'dts_hd_ma'
  | 'dts_hd_hra'
  | 'lpcm'
  | 'flac'
  | 'opus'
  | 'mp3'
  | 'vorbis'
  | 'other'
export interface AudioRule {
  languages: string[]
  original: boolean | null // in the job's original language
  codecs: AudioCodec[]
  min_channels: number | null // channel count: 5.1 = 6
  max_channels: number | null
  commentary: boolean | null
  visual_impaired: boolean | null // audio description
  first_only: boolean
  track: TrackOverride // exclude = leave out
  extra: TrackOverride[]
}
export interface TemplateAudio {
  mode: 'position' | 'rules'
  slots: AudioSlot[]
  rules: AudioRule[]
  others: 'keep' | 'exclude'
}
export type SubFormat = 'srt' | 'pgs' | 'ass' | 'vobsub' | 'tx3g' | 'other'
// A template's subtitles: each track (added files too) takes the first rule it matches (empty
// lists and null = any; forced/SDH/commentary by flag or title); kept tracks go in rule order.
export interface SubRule {
  languages: string[]
  formats: SubFormat[]
  forced: boolean | null
  hearing_impaired: boolean | null
  commentary: boolean | null
  track: TrackOverride // exclude = leave out; title and flags (a default goes to the first track only)
}
export interface TemplateSubs {
  rules: SubRule[]
  others: 'keep' | 'exclude' // tracks no rule matches
  name_untitled?: boolean // a kept track left untitled is named from its language and flags ("English (SDH)")
  sort?: SubSort // rules: the rules' order; language / title: Settings' languages first, then A-Z
}
export type SubSort = 'rules' | 'language' | 'title'
export interface Presets {
  video: Preset<VideoPresetData>[]
  encoder: Preset<EncoderSettings>[]
  audio: Preset<AudioPresetSettings>[]
  template: Preset<Template>[]
  template_defaults: Record<string, string> // rule set id -> its default template's name
  subs_default?: TemplateSubs | null // Settings: subtitle rules for new jobs whose template has none
  encoder_starters: Preset<EncoderSettings>[] // built in for every rule set (core/video/starters.py)
  // plugin presets that differ from what their plugin ships, which the next start puts back (absent: older server)
  plugin_stale?: { plugin: string; kind: PresetKind; key: string; shipping?: string | null }[]
}
export type PresetKind = 'video' | 'encoder' | 'audio' | 'template'

// A tool's process priority (a nice value on Linux).
export type Priority = 'idle' | 'below_normal' | 'normal' | 'above_normal' | 'high'

// Start when idle (core/idle.py): a standing rule; start_from/until are local "HH:MM", both or neither.
export interface IdleStart {
  enabled: boolean
  minutes: number
  start_from: string | null
  until: string | null
  pause_in_use: boolean
}

export interface QueueState {
  active_ids: string[]
  waiting: Record<string, string>
  running: boolean
  current: string | null
  stop_after_current: boolean
  scheduled_start: number | null // Start at: epoch seconds
  missed_start: number | null // a scheduled start that was dropped (passed while closed, or found late)
  idle_start: IdleStart
  idle_supported: boolean // this system's idle time can be read
  idle_paused: boolean // paused by idle_start's pause_in_use: resumes by itself once idle
  paused: boolean // the running job's tools and the index lane's are suspended
  priority: Priority | null // chosen on the toolbar for the running ones; null = the Settings'
  queued: number
  indexing: string | null // the job the index lane is on
  sampling: string | null // the job whose test encode the index lane runs
  scanning: string | null // the job whose field scan the index lane runs
  index_queued: number
  index_held: number // of index_queued, the ones waiting while an encode reads their disk
}

// A finished file a start could reuse (POST /api/queue/reuse), by section of the job.
export interface ReuseOffer {
  id: string // "video", "audio.2"
  label: string
  file: string
  size: number
  seconds: number // how long it took to make (0 when unknown)
  finished: number | null // epoch seconds
  current: boolean // made with today's settings
  origin: string // another job's folder on the source it's linked from ("" = the job's own)
}

export interface ReuseJob {
  id: string
  name: string
  label: string
  offers: ReuseOffer[]
}

export interface MatchedJob {
  existing_id: string | null
  existing_status: string | null
  source: string
  encode: string | null
  subtitles: string[]
  subtitle_info: SubtitleLabel[] // the same files, described from their names and assigned languages
  chapters: string | null
  encode_state: string
  matches: Record<string, SubtitleMatch> // how each of its files (encode, chapters, subtitles) matched
  details?: Record<string, string> // for a guess, what it went on, in words
  patterns?: Record<string, string> // a file matched by a remembered pattern -> that pattern's shape
}

/** A matched subtitle file as Matched files shows it, with any language assigned at import. */
export interface SubtitleLabel {
  path: string
  language: string // "und" when no language was detected or assigned
  language_name: string
  format: string // its extension: srt, ass, sup, idx
  tags: string[] // forced, sdh, dub, synced
  track: number | null // the source track it was extracted from (_trackN_)
  match: SubtitleMatch | null // why it went to this job, read from the two names
}

/** How a file went to its source, strongest first: matched by the user, a pattern the user taught before, starts with the source's name, the
 * same episode (SxxEyy, or its episode number alone), its number lines up with the source's in a numbered set,
 * its name is closest to this source's of the batch, chapters from StaxRip's temp folder, taken by the batch's
 * only source, or taken by the only source though its name carries another SxxEyy. */
export type SubtitleMatch =
  'manual' | 'learned' | 'name' | 'episode' | 'number' | 'similar' | 'staxrip' | 'only_source' | 'other_episode'

/** A source offered for an unmatched file: the way the user matched a file of its shape, its episode number,
 * or the closest name; detail says what it went on. */
export interface MatchSuggestion {
  source: string
  why: 'pattern' | 'episode' | 'similar'
  detail?: string
}

/** /api/match/timing's answer for one subtitle: late, early or (null) it fits its source's length. */
export interface SubtitleTiming {
  verdict: 'late' | 'early' | null
  last_ms: number
  source_ms: number
}

export interface MatchResult {
  jobs: MatchedJob[]
  unmatched: string[]
  held: string[] // the unmatched files the user set to no source
  spare?: Record<string, string> // left over: their source already has one of their kind (file -> source)
  suggestions: Record<string, MatchSuggestion[]> // per unmatched file, best first
}

export interface DirListing {
  path: string
  parent: string | null
  dirs: { name: string; path: string; mtime: number }[]
  files: { name: string; path: string; size: number; mtime: number }[]
}

export interface PathKind {
  path: string
  kind: 'file' | 'folder' | 'missing' | 'outside'
}

export interface CommandStep {
  id: string
  label: string
  command: string
  lines: string[] // one per piped command, as the editor shows them
  editable: boolean
  reason: string // why it can't be edited
  generated: string[] | null // an edited step: VideoForge's own lines
}

// The Settings page (GET/PUT /api/config)
export interface ToolSetting {
  name: string
  label: string
  purpose: string
  folder: boolean
  path: string // in use
  default: string // from videoforge.toml
  custom: string | null // set on the Settings page
}

export interface ConfigState {
  concurrency?: {
    enabled: boolean
    total: number
    limit_samples: boolean
    encoders: Record<string, { cap: number; run_alone: boolean }>
  }
  tools: ToolSetting[]
  x265_avx512?: boolean // shared by every profile on the server
  roots: string[]
  roots_custom: boolean
  default_roots: string[]
  rule_set: string
  rule_set_default: string
  rule_sets: { id: string; name: string }[]
  restart: string[]
  index_waits_for_disk: boolean // batch indexing holds a job back while an encode reads its disk
  index_during_video: boolean // ... but not while the encode only encodes video
  sample_quality: boolean // a test encode measures its quality (SSIMULACRA2, XPSNR, CVVDP) after it
  cvvdp_gpu: string // the GPU that measures CVVDP, by name; '' for the fastest
  cvvdp_screen: CvvdpScreen
  auto_index: boolean // a new job goes in the index lane once probed
  auto_crop: boolean // ... and its crop is detected (after the index)
  subs_first: string[] // language tags the subtitle sort puts first, in order
  subs_kinds: boolean // ... and a language's tracks go forced, full, SDH, commentary
  appearance?: AppearanceSettings | null // the profile's look; null = never chosen
  naming: Record<string, NamePolicy> // rule set id -> the name template's switches; left out = as templates say
  parallel_audio: number // audio encodes at once beside a job's video; 0 = one by one
  parallel_audio_default: number // videoforge.toml's
  work_root?: string | null // shared by all profiles
  delete_work_dir: boolean // delete a done job's work files (records and log copied to records_dir first)
  delete_work_dir_default: boolean // videoforge.toml's
  encoder_priority: Priority // the video encode's (the encoder and the vspipe feeding it)
  encoder_priority_default: Priority // videoforge.toml's
  tool_priority: Priority // every other tool's
  tool_priority_default: Priority // videoforge.toml's
  priorities: Priority[]
  records_dir: string
  data_dir: string // the server's data folder: database, logs, kept job records, plugins
  notifications: NotificationDestination[]
  notification_events: { id: NotificationEvent; label: string; default: boolean }[]
  actions: ActionSetting[]
  action_kinds: { id: ActionKind; label: string }[]
  action_tokens: { job: Record<string, string>; queue: Record<string, string> } // {token}: what it stands for
  allow_commands: boolean // videoforge.toml [actions] commands
  plugins: PluginsState
  custom_audio: CustomAudioEncoder[]
  custom_audio_problems: Record<string, string[]> // by id: why one isn't offered (e.g. [actions] commands is off)
  audio_macros: AudioMacro[]
  custom_audio_tools: string[] // the macros a command may start with
}

export type ActionKind = 'command' | 'move' | 'copy' | 'webhook' | 'shutdown' | 'sleep'

// What runs after a job ends or the queue finishes: target is the command line, the folder or the URL.
export interface ActionSetting {
  name: string
  kind: ActionKind
  target: string
  enabled: boolean
  events: NotificationEvent[]
  overwrite: boolean // move / copy: replace a file already there
}

export interface PluginInfo {
  id: string
  name: string
  version: string
  description: string
  source: string // its folder, or the entry point
  events: string[] // the event types it handles
  enabled: boolean
}

export interface PluginSetting {
  key: string
  label: string
  type: 'text' | 'password' | 'checkbox' | 'integer' | 'choice'
  help: string
  required: boolean
  default: string | boolean | number | null
  choices: string[]
}

export interface ManagedPlugin {
  id: string
  name: string
  version: string
  description: string
  source: string
  settings: PluginSetting[]
  values: Record<string, string | boolean | number>
  configured_passwords: string[]
  removable: boolean
  revision: string
  pending: 'install' | 'replace' | 'remove' | null
  enabled: boolean
  enabled_at_start: boolean // the switch as this run started
  running: boolean
  running_version: string | null
  events: string[]
  error: string | null
}

export interface PluginInventory {
  folder: string
  items: ManagedPlugin[]
  failures: string[]
  management_enabled: boolean
  restart: string[]
}

export interface PluginRepository {
  url: string
  name: string
  token_set: boolean
  problem: string // why it couldn't be read
  left_out: string[] // entries that aren't described properly
  plugins: number
}

// A plugin a repository offers, against what is installed (plugins/catalog.py).
export interface CatalogPlugin {
  id: string
  name: string
  summary: string
  author: string
  homepage: string
  repository: string
  repository_name: string
  version: string | null // the newest that fits this VideoForge
  date: string
  changes: string
  newer: string // a version that doesn't fit, and why
  installed: string | null
  state: 'new' | 'current' | 'update' | 'replace' | 'elsewhere' | 'pending' | 'unfit'
}

export interface PluginCatalog {
  repositories: PluginRepository[]
  plugins: CatalogPlugin[]
}

export interface PluginPreview {
  plugin: {
    id: string
    name: string
    version: string
    description: string
    api_version: number
    settings: PluginSetting[]
  }
  current: { id: string; name: string; version: string } | null
  revision: string
}

export interface PluginsState {
  folder: string
  loaded: PluginInfo[]
  disabled: { id: string; source: string; enabled: boolean }[] // switched off: found, not loaded
  failures: { id: string | null; source: string; reason: string }[]
}

export type NotificationEvent = 'job_done' | 'job_failed' | 'job_cancelled' | 'queue_finished' | 'node_offline'

// Where job and queue news goes: an Apprise URL and the events it wants.
export interface NotificationDestination {
  name: string
  url: string
  enabled: boolean
  events: NotificationEvent[]
}

export type ToolStatus = 'ok' | 'unknown' | 'unsupported' | 'missing' | 'broken'

export interface ToolCheck {
  name: string
  label: string
  purpose: string
  path: string
  found: string
  status: ToolStatus
  version: string
  detail: string
  avx512?: boolean | null // x265 only, null when support could not be checked
}

export type StepStatus = 'pending' | 'running' | 'done' | 'reused' | 'failed' | 'cancelled'

// One step of a job's last run (GET /jobs/<id>/steps adds its output lines).
export interface StepRun {
  id: string
  label: string
  command: string // '' = runs inside VideoForge
  status: StepStatus
  exit_code: number | null
  seconds: number
  error: string
}

export interface StepOutput extends StepRun {
  lines: string[]
  partial: boolean // only the saved tail is left (after a restart)
}

// The source's field scan (core/video/fieldscan.py), as the job view sends it (server/views.py field_scan_view):
// what its fields hold, and what the Video tab's Apply sets (core filters.FieldFix). Helpers: lib/fieldScan.ts
export type FieldVerdict = 'progressive' | 'telecine' | 'shifted' | 'hybrid' | 'interlaced' | 'unknown'

export interface FieldScanReport {
  verdict: FieldVerdict
  order: '' | 'tff' | 'bff' // the content's; "" when there is nothing to match
  stream_order: '' | 'tff' | 'bff' | 'progressive' // the source's flag ("" when it sets none)
  frames: number
  fps_num: number
  fps_den: number
  moving: number // frames with motion
  combed: number // moving frames combed as decoded
  left_tff: number // moving frames field matching leaves combed, at each order
  left_bff: number
  fallback: number // frames (moving or not) left combed at `order`: the hybrid chain deinterlaces them
  cadence: number | null // the share of combed frames on 2 of every 5 positions (telecine's 3:2)
  jitter: number | null // Bwdif's frame-to-frame difference BFF over TFF (>1: top field first)
  strip: string // one character per `chunk` frames: . P T h I (STRIP_KINDS)
  stretches: [number, number, number][] // first, last, frames left combed
  seconds: number
  chunk: number
  version: number
}

export interface FieldScanFix {
  step: FilterStep | null // the only Field step to have (null: none, progressive video)
  pulldown: boolean
  source_filter: SourceFilter
  applied: boolean // the job's settings have it already
}

export interface FieldScanView {
  report: FieldScanReport | null // null until the index lane has scanned the source
  label?: string
  summary?: string // "Telecined film, top field first"
  mismatch?: boolean // the stream's field order isn't the content's
  fix?: FieldScanFix | null // null without a verdict
}

// --- Tools › Batch extract (core/extract.py) ---

export type ExtractKind = 'video' | 'audio' | 'subtitles' | 'attachment' | 'chapters' | 'tags'

export interface ExtractItem {
  key: string // "track:<id>", "attachment:<id>", "chapters", "tags"
  kind: ExtractKind
  id: number
  number: number // a track's TrackNumber (the output name's "_trackN_")
  codec: string // codec id; an attachment's MIME type
  format: string // mkvmerge's codec name ("SubRip/SRT")
  language: string // ISO 639-2 ("eng")
  name: string // track name; attachment file name
  default: boolean
  forced: boolean
  size: number | null // an attachment's bytes
  entries: number // chapters or tags
  frames: number | null
  suffix: string // "" when mkvextract can't write the track
  fast: boolean // a subtitle track read through the index
  full_read: boolean // mkvextract reads the whole file for it
}

export interface ExtractSource {
  path: string
  items: ExtractItem[]
  error: string
}

export type ExtractStatus = 'queued' | 'running' | 'done' | 'failed' | 'canceled'

export interface ExtractFileRun {
  path: string
  keys: string[]
  status: ExtractStatus
  fraction: number
  written: string[]
  kept: string[] // there already, left as they were
  fell_back: string[] // fast reads that failed: mkvextract wrote them
  full_read: boolean
  error: string
}

// Batch extract's output options, kept in the active profile.
export interface ExtractOptions {
  where: 'source' | 'folder'
  folder: string
  chapters: 'xml' | 'ogm'
  overwrite: boolean
}

export interface ExtractState {
  running: boolean
  folder: string | null
  files: ExtractFileRun[]
}

// --- Tools › Batch index (core/video/batch_index.py) ---

export interface IndexSource {
  path: string
  indexed: SourceFilter[] // the source filters with an index in its work folder already
}

export type IndexStatus = 'queued' | 'running' | 'done' | 'skipped' | 'failed' | 'canceled'

export interface IndexFileRun {
  path: string
  status: IndexStatus
  fraction: number
  built: SourceFilter[]
  kept: SourceFilter[] // there already, left as they were
  error: string // failed, or skipped: why (a job on the source is queued, running or in the index lane)
}

export interface IndexState {
  running: boolean
  filters: SourceFilter[]
  files: IndexFileRun[]
}

// --- Tools › Header edit (core/mkvheader.py) ---

export type HeaderFlag =
  | 'default'
  | 'forced'
  | 'enabled'
  | 'hearing_impaired'
  | 'visual_impaired'
  | 'text_descriptions'
  | 'original'
  | 'commentary'

export interface HeaderTrack {
  id: number
  number: number // TrackNumber: what mkvpropedit edits
  kind: 'video' | 'audio' | 'subtitles'
  codec: string
  format: string
  language: string // IETF tag when the file has one, else ISO 639-2
  name: string
  flags: Record<HeaderFlag, boolean>
}

export interface HeaderFile {
  path: string
  title: string
  tracks: HeaderTrack[]
  error: string
}

export interface HeaderChange {
  path: string
  title?: string // '' takes the title away
  tracks: {
    number: number
    kind: string
    name?: string
    language?: string
    flags?: Partial<Record<HeaderFlag, boolean>>
  }[]
}
