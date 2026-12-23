<script lang="ts">
  import { copyText } from '../lib/clipboard'
  // The job's VapourSynth processing: one preview, of the script's output (as in VapourSynth Editor),
  // and a side panel: Settings (crop, auto-crop, source filter, resize, the filter chain) or Script
  // (Run saves an edited body as the job's custom script, then shows its info and frames or the error).
  // With Settings the Crop toggle shows the crop lines: the output, less a resize after the crop, with
  // the cropped-off margins stacked back on, so the lines are on real pixels and the picture between
  // them is what the encode gets (a FillBorders after the crop included).
  // Auto refresh (on by default, kept in the browser): each saved change renders the frame again. Off,
  // as in VapourSynth Editor, changes still save at once but the frame waits for F5 or Refresh (or a
  // step to another frame, which is rendered as saved); the crop lines still follow at once. F5 never
  // reloads the page here, so it can't lose unsaved script edits; in the Script panel it runs the script.
  // Every save hands us a new `job` object, so effects key on derived values (jobId, scriptKey)
  // that only change when the content does; otherwise each save would remount the preview.
  // Opening a job never indexes its source: until it's indexed the preview is an index panel (Index
  // now puts the job first in the queue's index lane, one job at a time; it's locked meanwhile).
  // A queued, running or done job opens its source only on Show preview, so clicking through the queue loads nothing
  // (vv.open remembers it, per job). One already on screen stays when the job is queued.
  // Compare (with Settings; a choice it can't make yet says what it needs): the script without its filters against
  // the output, or the encoder's input against its output, the script's frame and the encoded one, flipped with C
  // (each flip's other side is loaded beside it), or both at once either side of a line (Split). A done run's
  // encode has the output's frames; a test encode its own (the sample's blocks back to back), so its frame is kept
  // apart (sampleFrame) and the notice says which frame of the script it is.
  // Bookmarks (vv.marks, lib/marks.ts) are in the script's frames; the test encode's compare maps them to its own.
  import { onDestroy, untrack } from 'svelte'
  import { saves } from '../lib/saves'
  import { toast } from 'svelte-sonner'
  import { api } from '../lib/api'
  import { app } from '../lib/state.svelte'
  import { layout } from '../lib/layout.svelte'
  import { videoView } from '../lib/videoView.svelte'
  import { basename, clipLength, hdrFormats, languageName } from '../lib/format'
  import {
    applyFieldFix,
    fixChanges,
    share,
    STRIP_KINDS,
    stretchTimes,
    stripCells,
    verdictNote,
  } from '../lib/fieldScan'
  import { sampleMarks, scriptFrame, toggleMark, writeMarks } from '../lib/marks'
  import { fitted, previewShape, resizeInput, type Geometry } from '../lib/resize'
  import {
    SOURCE_FILTERS,
    type ClipInfo,
    type Crop,
    type FieldScanFix,
    type JobDetail,
    type PreviewStage,
    type SourceFilter,
    type VideoSettings,
  } from '../lib/types'
  import FramePreview from './FramePreview.svelte'
  import CheckIcon from '@lucide/svelte/icons/check'
  import Columns2Icon from '@lucide/svelte/icons/columns-2'
  import CopyIcon from '@lucide/svelte/icons/copy'
  import DownloadIcon from '@lucide/svelte/icons/download'
  import CropIcon from '@lucide/svelte/icons/crop'
  import DatabaseZapIcon from '@lucide/svelte/icons/database-zap'
  import EyeIcon from '@lucide/svelte/icons/eye'
  import SquareIcon from '@lucide/svelte/icons/square'
  import MaximizeIcon from '@lucide/svelte/icons/maximize'
  import MinimizeIcon from '@lucide/svelte/icons/minimize'
  import PlayIcon from '@lucide/svelte/icons/play'
  import RefreshCwIcon from '@lucide/svelte/icons/refresh-cw'
  import WandSparklesIcon from '@lucide/svelte/icons/wand-sparkles'
  import { Button } from '$lib/components/ui/button'
  import { Checkbox } from '$lib/components/ui/checkbox'
  import { Input } from '$lib/components/ui/input'
  import { NativeSelect } from '$lib/components/ui/native-select'
  import * as Tabs from '$lib/components/ui/tabs'
  import { Toggle } from '$lib/components/ui/toggle'
  import * as ToggleGroup from '$lib/components/ui/toggle-group'
  import Tip from './Tip.svelte'
  import Advanced from './Advanced.svelte'
  import FilterChain from './FilterChain.svelte'
  import PresetMenu from './PresetMenu.svelte'
  import ResizeEditor from './ResizeEditor.svelte'
  import ScriptEditor from './ScriptEditor.svelte'

  let { job, save, editable }: { job: JobDetail; save: (v: VideoSettings) => Promise<void>; editable: boolean } =
    $props()

  // Preview, panel, frame, zoom, scroll and the script editor's text, kept per job (JobEditor remounts this per job).
  const vv = videoView(untrack(() => job.id))
  type Stage = 'crop' | 'output'
  const scripting = $derived(vv.panel === 'script') // the preview shows the script's runs
  // A custom body has no crop step to draw: the crop lines are for the generated chain.
  const canCrop = $derived(vv.panel === 'settings' && job.spec.video.custom === null)
  const stage = $derived<Stage>(canCrop && vv.cropView ? 'crop' : 'output')
  let info = $state<Record<Stage, ClipInfo | null>>({ crop: null, output: null })
  const compare = $derived(
    vv.panel === 'settings' && vv.compare !== 'off' && job.compare[vv.compare] ? vv.compare : 'off',
  )
  const PAIRS = {
    sample: ['sample-in', 'sample'],
    encode: ['output', 'encode'],
    filters: ['unfiltered', 'output'],
  } as const satisfies Record<string, [PreviewStage, PreviewStage]>
  // Each side's name: [in, out] for the notice, and for the toggle that picks one.
  const NAMES = {
    sample: { notice: ['Input (the script)', 'Test encode'], toggle: ['Input', 'Encoded'] },
    encode: { notice: ['Input (the script)', 'Encode'], toggle: ['Input', 'Encoded'] },
    filters: { notice: ['Before filters', 'After filters'], toggle: ['Before', 'After'] },
  } as const
  const pair = $derived<readonly [PreviewStage, PreviewStage] | null>(compare === 'off' ? null : PAIRS[compare])
  let pairInfo = $state<[ClipInfo, ClipInfo] | null>(null)
  let pairError = $state('')
  let infoError = $state('')
  let version = $state(0)
  let auto = $state(readAuto()) // a save renders the frame again; off, it waits for F5 / Refresh
  let stale = $state(false) // saved changes the frame doesn't show yet (auto off)
  let detecting = $state(false)
  let cropOrigin = $state('') // the last auto crop's source, shown under its button
  // The editable copy; the effect below resets it when the job changes on the server.
  let video = $state<VideoSettings>(untrack(() => structuredClone($state.snapshot(job.spec.video)) as VideoSettings))
  let saving = $state(false)
  // The script editor (in vv): the server's parts, the edited body, and the last Run's result.
  let running = $state(false)
  let refreshSeq = 0
  let refreshedKey = ''
  let adoptNext = false
  const dirty = $derived(!!vv.parts && vv.body !== vv.parts.body.join('\n'))
  const jobId = $derived(job.id)
  // The subtitle the job burns into the picture (ticked in the Subtitles tab): named here, with where the script
  // draws it, since it changes the picture the preview shows (core/video/burn.py).
  const burned = $derived(job.plan?.burn ?? null)
  const burnedName = $derived(
    burned
      ? [
          burned.external_path ? basename(burned.external_path) : `Subtitle #${burned.id}`,
          burned.format.toUpperCase(),
          burned.language ? languageName(burned.language) : '',
          burned.title,
        ]
          .filter(Boolean)
          .join(' · ')
      : '',
  )
  const burnedWhere = $derived.by(() => {
    if (!burned) return ''
    const cropped = Object.values(video.crop).some((v) => v)
    if (video.custom !== null) return 'Drawn after the custom script body, as it is.'
    if (burned.format === 'srt' || burned.format === 'ass') return 'Drawn on the cropped picture.'
    if (!cropped) return 'Drawn on the full picture.'
    if (burned.format === 'pgs')
      return 'Placed on the cropped picture: a caption in the black bars moves into the picture instead of being cut off.'
    return "Drawn before the crop: a caption in the black bars is cut off with them (VobSub isn't placed)."
  })

  // A value, not job: every save brings a new job object, and an effect reading through it reruns each time.
  const sourceFilter = $derived(job.spec.video.source_filter)
  const scriptKey = $derived(job.id + JSON.stringify(job.spec.video) + job.spec.encoder.depth)
  const live = $derived(app.jobs.find((j) => j.id === job.id)) // live status and progress
  const indexStatus = $derived(live?.status ?? job.status)
  const waits = $derived(['queued', 'running', 'done'].includes(indexStatus)) // set up: its preview waits for a click
  let open = $state(untrack(() => !waits || vv.open))
  $effect(() => {
    if (!waits) open = true // unqueued, or to be run again
  })
  // The source's index is there (for the job's source filter) and the preview is wanted: only then is the clip opened.
  const ready = $derived(job.indexed && open)

  function showPreview() {
    if (waits) vv.open = true
    open = true
  }

  async function indexNow() {
    try {
      await saves.flush()
      const r = await api.index([jobId], true)
      if (!r.taken.length)
        toast.info('Not indexed', { description: 'A queued or running job is indexed when its run starts.' })
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    }
  }

  // Expanded is for this tab only: leaving it (another tab, job or page) puts the layout back.
  $effect(() => () => (layout.videoExpanded = false))

  // Turning the edges view on expands the editor, for room; turning it off restores it, unless it was
  // expanded before (then it stays as it was).
  let expandedForEdges = false
  function setEdges(on: boolean) {
    vv.edges = on
    if (on && !layout.videoExpanded) {
      layout.videoExpanded = true
      expandedForEdges = true
    } else if (!on && expandedForEdges) {
      layout.videoExpanded = false
      expandedForEdges = false
    }
  }

  // A new job (or a change made elsewhere) resets the local copy. Not while an edit waits to be
  // saved: a save landing mid-wheel would put back the crop it sent, and the next save would keep it.
  let lastJob = ''
  let lastId = ''
  let lastCrop = ''
  let queued = false
  $effect(() => {
    const key = job.id + JSON.stringify(job.spec.video)
    if (key !== lastJob) {
      lastJob = key
      const crop = JSON.stringify(job.spec.video.crop)
      const before = lastCrop
      lastCrop = crop
      if (queued && job.id === lastId) {
        // An auto crop that finished while an edit of something else waits: the edit's save must not undo it.
        untrack(() => {
          if (crop !== before && JSON.stringify(video.crop) === before) video.crop = JSON.parse(crop) as Crop
        })
        return
      }
      lastId = job.id
      video = structuredClone($state.snapshot(job.spec.video)) as VideoSettings
    }
  })

  // Called from effects: it must not read `info` before its await, or the effect that
  // resets `info` would depend on it and loop. A failure keeps the last good info, so the
  // preview keeps its frame (under the error) instead of unmounting.
  async function loadInfo(st: Stage) {
    const id = jobId
    let value: ClipInfo | null = null
    try {
      value = await api.clipInfo(id, st)
      infoError = ''
    } catch (e) {
      infoError = e instanceof Error ? e.message : String(e)
    }
    if (id === jobId) info = { ...info, [st]: value ?? info[st] }
  }

  $effect(() => {
    void jobId
    void sourceFilter // another filter: its own clip (and index)
    if (!ready) return
    // A script view left with a good run shows its output again at once (the rerun refreshes it).
    const ran = untrack(() => vv.checked)
    info = { crop: null, output: ran?.ok ? ran.info : null }
  })

  // Settings: the shown stage's info, again after each save. The script panel runs the script itself
  // (refresh), which brings the output info with it.
  $effect(() => {
    if (ready && vv.panel === 'settings') {
      void version
      void sourceFilter
      loadInfo(stage)
    }
  })

  // Reload the script and run it. After a Run's save the server's body is taken even over local edits.
  // A failed run keeps the last good output info and frame (no version bump), so the preview stays
  // where it was. Called from an effect: nothing it writes is read before the first await.
  async function refresh() {
    const id = jobId
    const adopt = adoptNext
    adoptNext = false
    refreshedKey = scriptKey + ready
    const seq = ++refreshSeq
    running = true
    try {
      const p = await api.script(id).catch(() => null)
      if (seq !== refreshSeq || !p) return
      const keep = dirty && !adopt
      vv.parts = p
      if (!keep) vv.body = p.body.join('\n')
      if (!ready) return // shown, not run: running opens the source
      const c = await api
        .checkScript(id)
        .catch((e) => ({ ok: false as const, error: String(e.message ?? e), line: null }))
      if (seq !== refreshSeq) return
      vv.checked = c
      if (c.ok) {
        info = { ...info, output: c.info }
        stale = false
        version++
      }
    } finally {
      if (seq === refreshSeq) running = false
    }
  }

  // Script panel: run whenever the script's inputs change (once per change, not per job event).
  $effect(() => {
    if (vv.panel === 'script') {
      const key = scriptKey + ready
      untrack(() => key !== refreshedKey && refresh())
    }
  })

  async function run() {
    showPreview()
    const before = refreshSeq
    if (dirty && editable) {
      clearTimeout(timer)
      queued = false
      video.custom = vv.body
      adoptNext = true
      saving = true
      try {
        await save($state.snapshot(video) as VideoSettings)
      } finally {
        saving = false
      }
    }
    // The save's new job usually starts the run through the effect already. If the save
    // failed, run what the server has but keep the edits.
    if (refreshSeq === before) {
      adoptNext = job.spec.video.custom === video.custom
      await refresh()
    }
  }

  function useGenerated() {
    video.custom = null
    if (vv.parts) vv.body = vv.parts.body.join('\n') // not dirty, so the reload takes the generated body
    commit(0)
  }

  let timer: ReturnType<typeof setTimeout> | undefined
  function commit(delay = 350) {
    clearTimeout(timer)
    // A keep-AR resize follows the crop at once (the server fits it the same way on save).
    if (video.resize) video.resize = fitted(video.resize, resizeIn)
    queued = true
    timer = setTimeout(flushEdit, delay)
  }

  function flushEdit() {
    if (!queued) return
    clearTimeout(timer)
    void (async () => {
      queued = false
      saving = true
      try {
        await save($state.snapshot(video) as VideoSettings)
        if (auto) version++
        else stale = true
      } finally {
        saving = false
      }
    })()
  }
  onDestroy(saves.register(flushEdit))

  // Render the frame (and its info) again with the saved settings.
  function refreshPreview() {
    stale = false
    version++
  }

  // A step to another frame (or the crop lines switched) renders it as saved: that is the refresh.
  $effect(() => {
    void vv.frame
    void stage
    untrack(() => stale && refreshPreview())
  })

  // The side panel's width: one for Settings and Script, dragged by the splitter and remembered.
  const PANEL_MIN = 288
  let panelW = $state(readPanelW())
  let rowW = $state(0) // the row the splitter sits in: bounds the panel (clampPanel), and the splitter's aria-valuemax
  let dragging = $state(false)
  function readPanelW(): number {
    try {
      const n = Number(localStorage.getItem('videoforge.videoPanelW'))
      return n >= PANEL_MIN ? n : 384
    } catch {
      return 384
    }
  }
  function clampPanel(w: number, total: number): number {
    return Math.round(Math.min(Math.max(w, PANEL_MIN), Math.max(PANEL_MIN, total * 0.7)))
  }
  function splitDown(e: PointerEvent) {
    e.preventDefault()
    ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
    dragging = true
  }
  function splitMove(e: PointerEvent) {
    if (!dragging) return
    const box = (e.currentTarget as HTMLElement).parentElement!.getBoundingClientRect()
    panelW = clampPanel(box.right - e.clientX, box.width)
  }
  function splitUp() {
    if (!dragging) return
    dragging = false
    try {
      localStorage.setItem('videoforge.videoPanelW', String(panelW))
    } catch {
      // storage blocked: the width lasts until reload
    }
  }
  function splitKey(e: KeyboardEvent) {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return
    e.preventDefault()
    panelW = clampPanel(
      panelW + (e.key === 'ArrowLeft' ? 24 : -24),
      (e.currentTarget as HTMLElement).parentElement!.getBoundingClientRect().width,
    )
    try {
      localStorage.setItem('videoforge.videoPanelW', String(panelW))
    } catch {
      // storage blocked
    }
  }

  // The whole script (generated head + body + tail) as one text, for vsedit or a bug report.
  const fullScript = () => (vv.parts ? [...vv.parts.head, ...vv.body.split('\n'), ...vv.parts.tail].join('\n') : '')
  function saveScript() {
    const url = URL.createObjectURL(new Blob([fullScript() + '\n'], { type: 'text/x-python' }))
    const a = document.createElement('a')
    a.href = url
    a.download = `${(job.output_name ?? 'script').replace(/\.[^.]+$/, '')}.vpy`
    a.click()
    URL.revokeObjectURL(url)
  }
  async function copyScript() {
    const text = fullScript()
    try {
      await copyText(text)
      toast.success('Script copied', { description: `${text.split('\n').length} lines` })
    } catch {
      toast.error('Could not copy the script')
    }
  }

  function readAuto(): boolean {
    try {
      return localStorage.getItem('videoforge.autoRefresh') !== '0'
    } catch {
      return true // storage blocked
    }
  }

  function setAuto(on: boolean) {
    auto = on
    try {
      localStorage.setItem('videoforge.autoRefresh', on ? '1' : '0')
    } catch {
      /* storage blocked */
    }
    if (on && stale) refreshPreview()
  }

  function onkeydown(e: KeyboardEvent) {
    if (e.key === 'Escape' && !e.defaultPrevented && layout.videoExpanded) layout.videoExpanded = false
    else if (e.key === 'F5' && !e.ctrlKey && !e.altKey && !e.metaKey) {
      e.preventDefault()
      showPreview()
      if (!scripting) refreshPreview()
      else if (!running && !saving && ready) run()
    } else if ((e.key === 'c' || e.key === 'C') && compare !== 'off' && !e.ctrlKey && !e.altKey && !e.metaKey) {
      const t = e.target
      if (t instanceof HTMLElement && (t.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName)))
        return
      e.preventDefault()
      vv.shows = vv.shows === 'in' ? 'out' : 'in'
    }
  }

  // The compare's two clips (the same frames): again for a new sample or output.
  const pairKey = $derived(
    `${compare} ${job.sample?.finished ?? ''} ${job.output ?? ''} ${ready} ${compare === 'filters' ? scriptKey : ''}`,
  )
  $effect(() => {
    void pairKey
    const both = pair
    pairInfo = null
    pairError = ''
    if (!both || !ready) return
    const id = jobId
    Promise.all([api.clipInfo(id, both[0]), api.clipInfo(id, both[1])]).then(
      ([a, b]) => id === jobId && (pairInfo = [a, b]),
      (e) => id === jobId && (pairError = e instanceof Error ? e.message : String(e)),
    )
  })
  const compared = $derived.by(() => {
    if (!pair || !pairInfo) return null
    const side = vv.shows === 'in' ? 0 : 1
    const i = pairInfo[side]
    return {
      stage: pair[side],
      other: pair[1 - side],
      info: i,
      frames: Math.min(pairInfo[0].frames, pairInfo[1].frames),
    }
  })
  const compareNotice = $derived.by(() => {
    if (!compared || compare === 'off') return null
    const [input, output] = NAMES[compare].notice
    const [shown, other] = vv.shows === 'in' ? [input, output] : [output, input]
    const sides = vv.split ? `Left: ${shown} · Right: ${other}` : shown
    const where =
      compare === 'sample' && job.sample
        ? ` · frame ${vv.sampleFrame} of the sample, ${scriptFrame(vv.sampleFrame, job.sample)} of the script`
        : ''
    const stale = compare === 'sample' && job.sample && !job.sample.current ? ' · made before the last changes' : ''
    return `${sides}${where}${stale} · C ${vv.split ? 'swaps' : 'flips'}`
  })

  // Bookmarks: frame n of the script marked or unmarked (kept in this browser, per job).
  function mark(n: number) {
    vv.marks = toggleMark(vv.marks, n)
    writeMarks(jobId, vv.marks)
  }
  // The compare's bookmarks in its clip's frames: a test encode's own numbers hold the marks inside its blocks.
  const compareMarks = $derived(
    compare === 'sample' && job.sample && compared ? sampleMarks(vv.marks, job.sample, compared.frames) : vv.marks,
  )
  function compareMark(n: number) {
    mark(compare === 'sample' && job.sample ? scriptFrame(n, job.sample) : n)
  }

  // Crop edits from the side panel show the lines (the picture only shows them in the crop view).
  function setCrop(side: keyof Crop, value: number) {
    const v = Math.max(0, Math.round(value / 2) * 2)
    video.crop = { ...video.crop, [side]: v }
    cropOrigin = ''
    vv.cropView = true
    commit()
  }

  async function autoCrop() {
    detecting = true
    try {
      const { origin, ...crop } = await api.autocrop(jobId, 20)
      const same = (Object.keys(crop) as (keyof Crop)[]).every((side) => crop[side] === video.crop[side])
      video.crop = crop
      cropOrigin = origin
      vv.cropView = true
      commit(0)
      // Detection can take a tenth of a second: a result that moves no crop line has to say so.
      if (!Object.values(crop).some((v) => v))
        toast.info('Auto-crop found nothing to crop', {
          description:
            'The picture reaches every edge in at least one of the 20 frames it checked. If other frames have black bars, set the crop by hand.',
        })
      else if (same)
        toast.info('Auto-crop found the same crop', {
          description: `Left ${crop.left}, top ${crop.top}, right ${crop.right}, bottom ${crop.bottom}`,
        })
    } catch (e) {
      toast.error('Auto crop failed', { description: e instanceof Error ? e.message : String(e) })
    } finally {
      detecting = false
    }
  }

  function openScript() {
    vv.panel = 'script'
  }

  // The other stage's info until this one's comes: switching the crop lines keeps the preview up.
  const current = $derived(info[stage] ?? info[stage === 'crop' ? 'output' : 'crop'])
  const notice = $derived.by(() => {
    if (!scripting)
      return stale ? { text: 'Changed. Press F5 or Refresh to see it on this frame.', tone: 'muted' as const } : null
    if (running) return { text: 'Running the script…', tone: 'muted' as const }
    if (vv.checked && !vv.checked.ok)
      return {
        text: `The script failed${vv.checked.line ? ` (line ${vv.checked.line})` : ''}. The frame shown is from the last run that worked.`,
        tone: 'bad' as const,
      }
    return null
  })
  // The probed source (its pixel aspect too), and the picture going into the resize step.
  const source = $derived.by<Geometry | null>(() => {
    const v = job.tracks?.video
    return v && v.width > 0 && v.height > 0
      ? { width: v.width, height: v.height, sarNum: v.sar_num ?? 1, sarDen: v.sar_den ?? 1 }
      : null
  })
  const resizeIn = $derived(source ? resizeInput(video, source) : null)
  // The shown frame's pixel shape, from the saved settings it was rendered with (the script panel's runs too).
  const shape = $derived(previewShape(job.spec.video, source, stage))
  // The uncropped frame's size: the crop view's, the probed source's, else the output's plus the saved crop (without a resize).
  const src = $derived.by(() => {
    if (info.crop) return info.crop
    if (source) return source
    const o = info.output
    const c = job.spec.video.crop
    return o && !job.spec.video.resize
      ? { width: o.width + c.left + c.right, height: o.height + c.top + c.bottom }
      : null
  })
  const outW = $derived(src ? src.width - video.crop.left - video.crop.right : 0)
  const outH = $derived(src ? src.height - video.crop.top - video.crop.bottom : 0)
  const SIDES: (keyof Crop)[] = ['left', 'top', 'right', 'bottom']
  // The source's HDR formats (HDR10, HDR10+, Dolby Vision ...), for the HDR section
  const hdr = $derived(job.tracks?.video ? hdrFormats(job.tracks.video.color, job.tracks.video.hdr) : [])
  const interlaced = $derived(['Interlaced', 'MBAFF', 'PAFF'].includes(job.tracks?.video?.scan_type ?? ''))
  // Pulldown flags (soft telecine): MediaInfo's scan order, such as "2:3 Pulldown" (core VideoInfo.pulldown)
  const pulldownFlags = $derived((job.tracks?.video?.scan_order ?? '').toLowerCase().includes('pulldown'))
  // The source's field scan (lib/fieldScan.ts): the index lane's, after the index
  const fieldScan = $derived(job.field_scan ?? null)
  const scanCells = $derived(fieldScan?.report ? stripCells(fieldScan.report, 96) : [])

  // Apply: the scan's chain as the Field step, and Apply pulldown and the source filter as it needs them
  function applyScan(fix: FieldScanFix) {
    const frames = fix.pulldown !== video.pulldown || fix.source_filter !== video.source_filter
    video = applyFieldFix(video, fix)
    if (frames) info = { crop: null, output: null } // other frames: the preview follows the saved job
    commit(0)
  }
</script>

<svelte:window {onkeydown} />

{#snippet compareTools()}
  {#if vv.panel === 'settings'}
    <Tip
      text={job.compare.filters || job.compare.sample || job.compare.encode
        ? "Compare two sides of the same frames: the script without and with its filters, or the encoder's input and what it encoded (C flips)"
        : 'Nothing to compare yet: add a filter to the chain, run a test encode (Encoder tab), or run the job'}
    >
      <NativeSelect
        aria-label="Compare"
        value={compare}
        onchange={(e) => {
          vv.compare = e.currentTarget.value as typeof vv.compare
          vv.shows = 'out'
        }}
      >
        <option value="off">Compare: off</option>
        <option value="filters" disabled={!job.compare.filters}
          >Compare: filters{job.compare.filters ? '' : ' (none in the chain)'}</option
        >
        <option value="sample" disabled={!job.compare.sample}
          >Compare: test encode{job.compare.sample ? '' : ' (run one on the Encoder tab)'}</option
        >
        <option value="encode" disabled={!job.compare.encode}
          >Compare: encode{job.compare.encode ? '' : ' (once the job is done)'}</option
        >
      </NativeSelect>
    </Tip>
    {#if compare !== 'off'}
      {@const names = NAMES[compare]}
      <ToggleGroup.Root
        type="single"
        variant="outline"
        spacing={1}
        value={vv.shows}
        onValueChange={(v) => v && (vv.shows = v as 'in' | 'out')}
      >
        <Tip
          text={compare === 'filters'
            ? "The script with only its crop, resize, IVTC or deinterlacing and burned-in subtitles, so its frames line up with the output's (C flips)"
            : "The encoder's input: the script's frame (C flips)"}
        >
          <ToggleGroup.Item
            value="in"
            class="px-3 data-[state=on]:border-primary data-[state=on]:bg-primary/15 data-[state=on]:text-foreground"
            >{names.toggle[0]}</ToggleGroup.Item
          >
        </Tip>
        <Tip
          text={compare === 'filters'
            ? 'The script with its filters: the output (C flips)'
            : 'The encoded frame (C flips)'}
        >
          <ToggleGroup.Item
            value="out"
            class="px-3 data-[state=on]:border-primary data-[state=on]:bg-primary/15 data-[state=on]:text-foreground"
            >{names.toggle[1]}</ToggleGroup.Item
          >
        </Tip>
      </ToggleGroup.Root>
      <Tip text="Shows both sides at once, on either side of a line you can drag. The side you picked is on the left.">
        <Toggle
          pressed={vv.split}
          onPressedChange={(on) => (vv.split = on)}
          class="data-[state=on]:bg-primary/15 data-[state=on]:text-foreground"
        >
          <Columns2Icon />Split
        </Toggle>
      </Tip>
      <!-- Which side is where, by the buttons: kept off the frame, so it covers none of the picture. -->
      {#if compareNotice}
        <span class="text-xs text-muted-foreground" aria-live="polite" data-compare-notice>{compareNotice}</span>
      {/if}
    {/if}
  {/if}
{/snippet}

<!-- A narrow tab (a phone, or 200% zoom) stacks the frame over the side panel, and the page scrolls: beside a
     384 px panel, under 44rem leaves the frame too small to judge a crop. -->
<div
  bind:clientWidth={rowW}
  class="flex min-h-0 gap-2 @max-[44rem]/job-tab:flex-col {dragging ? 'select-none' : ''} {layout.videoExpanded
    ? 'fixed inset-0 z-40 bg-background p-4 @max-[44rem]/job-tab:overflow-y-auto max-sm:p-2'
    : 'h-full @max-[44rem]/job-tab:h-auto'}"
>
  <div class="flex min-w-0 flex-1 flex-col gap-2 @max-[44rem]/job-tab:h-[60vh] @max-[44rem]/job-tab:flex-none">
    <!-- A save shows as the preview's spinner (saving), so the layout holds still; an error takes a line. -->
    <!-- in full: a missing plugin's line, then the raw error under it -->
    {#if infoError && !scripting}<p
        class="max-h-24 min-w-0 overflow-y-auto text-xs whitespace-pre-line text-destructive"
      >
        {infoError}
      </p>{/if}
    {#if job.indexed && !open}
      <div class="flex flex-1 flex-col items-center justify-center gap-4 rounded-lg border p-6 text-center">
        <p class="max-w-md text-sm text-muted-foreground">
          The preview of a queued, running or finished job opens only when you ask for it.
        </p>
        <Button variant="outline" onclick={showPreview}><EyeIcon />Show preview</Button>
      </div>
    {:else if !ready}
      <div
        class="flex flex-1 flex-col items-center justify-center gap-4 rounded-lg border p-6 text-center"
        aria-label="Index"
      >
        {#if indexStatus === 'indexing'}
          {@const p = live?.progress}
          <div class="text-base font-medium">Indexing the source…</div>
          <div class="flex w-full max-w-md items-center gap-3 text-sm text-info">
            <div class="h-2 flex-1 overflow-hidden rounded bg-muted">
              <div class="h-full bg-info transition-[width]" style="width:{(p?.fraction ?? 0) * 100}%"></div>
            </div>
            <span class="readout w-14 text-right">{p ? `${(p.fraction * 100).toFixed(0)}%` : '…'}</span>
          </div>
          <p class="max-w-md text-sm text-muted-foreground">
            You can't edit the job while its source is being indexed. The preview opens by itself when it's done.
          </p>
          <Button variant="outline" onclick={() => api.stopIndex([jobId])}><SquareIcon />Stop</Button>
        {:else if indexStatus === 'index-queued'}
          <div class="text-base font-medium">Waiting to be indexed</div>
          <p class="max-w-md text-sm text-muted-foreground">
            {#if live?.index_held}
              An encode is reading this source's disk, so indexing waits for it to finish. If that encode is another job
              of this source, indexing waits in any case. Otherwise Index this one next moves it to the front and skips
              the wait, and you can turn the disk wait off in Settings › Queue & indexing.
            {:else}
              Sources are indexed one at a time. The preview opens by itself when this one is done.
            {/if}
          </p>
          <div class="flex gap-2">
            <Button onclick={indexNow}><DatabaseZapIcon />Index this one next</Button>
            <Button variant="outline" onclick={() => api.stopIndex([jobId])}>Don't index</Button>
          </div>
        {:else}
          <div class="text-base font-medium">The source isn't indexed yet</div>
          <p class="max-w-md text-sm text-muted-foreground">
            Indexing lets the preview, auto-crop and the script's Run open the source. It reads the whole file once with
            {SOURCE_FILTERS.find((f) => f.id === job.spec.video.source_filter)?.label}, which takes minutes on a large
            remux. Sources are indexed one at a time. You can set crop, resize and filters before indexing starts, but
            not while it runs.
          </p>
          {#if live?.index_error}<p class="max-w-md text-sm text-destructive">
              The last index failed: {live.index_error}
            </p>{/if}
          <Button onclick={indexNow} disabled={!editable}><DatabaseZapIcon />Index now</Button>
        {/if}
      </div>
    {:else if compared}
      <FramePreview
        {jobId}
        source={job.spec.inputs.source}
        stage={compared.stage}
        prefetch={compared.other}
        frames={compared.frames}
        fps={compared.info.fps}
        width={compared.info.width}
        height={compared.info.height}
        {version}
        bind:frame={
          () => (compare === 'sample' ? vv.sampleFrame : vv.frame),
          (n) => (compare === 'sample' ? (vv.sampleFrame = n) : (vv.frame = n))
        }
        bind:zoom={vv.zoom}
        bind:boost={vv.boost}
        bind:scroll={vv.scroll}
        sar={previewShape(job.spec.video, source, 'output')}
        split={vv.split}
        bind:splitAt={vv.splitAt}
        marks={compareMarks}
        onmark={compareMark}
      >
        {#snippet tools()}{@render compareTools()}{/snippet}
      </FramePreview>
    {:else if compare !== 'off'}
      <div class="flex flex-1 flex-col items-center justify-center gap-3 border p-6 text-center text-muted-foreground">
        {#if pairError}
          <p class="max-w-md text-sm text-destructive">Can't compare: {pairError}</p>
        {:else}
          <p class="text-sm">Opening the encode… The first time, it's indexed before it opens.</p>
        {/if}
        <Button variant="outline" onclick={() => (vv.compare = 'off')}>Back to the preview</Button>
      </div>
    {:else if current}
      <FramePreview
        {jobId}
        source={job.spec.inputs.source}
        {stage}
        frames={current.frames}
        fps={current.fps}
        width={current.width}
        height={current.height}
        {version}
        crop={stage === 'crop' ? video.crop : null}
        bind:frame={vv.frame}
        bind:zoom={vv.zoom}
        bind:boost={vv.boost}
        bind:scroll={vv.scroll}
        bind:edges={() => vv.edges, setEdges}
        {notice}
        {saving}
        sar={shape}
        marks={vv.marks}
        onmark={mark}
        oncrop={editable && stage === 'crop'
          ? (c) => {
              video.crop = c
              commit()
            }
          : undefined}
      >
        {#snippet tools()}
          {@render compareTools()}
          {#if vv.panel === 'settings'}
            <Tip
              text={canCrop
                ? "Shows the output with the cropped-off margins put back around it, so you can see and drag the crop lines. A resize after the crop is left out. Turn it off to see the output as it's encoded."
                : "A custom script body is in use, so there's no crop step to show."}
            >
              <Toggle
                pressed={stage === 'crop'}
                disabled={!canCrop}
                onPressedChange={(on) => (vv.cropView = on)}
                class="data-[state=on]:bg-primary/15 data-[state=on]:text-foreground"
              >
                <CropIcon />Crop
              </Toggle>
            </Tip>
            <Tip
              text="On, each saved change renders the frame again. Off, the frame updates only when you press F5 or Refresh, or move to another frame."
            >
              <Toggle
                pressed={auto}
                onPressedChange={setAuto}
                class="data-[state=on]:bg-primary/15 data-[state=on]:text-foreground"
              >
                Auto
              </Toggle>
            </Tip>
            {#if !auto}
              <Tip text="Render the frame with the saved settings (F5)">
                <Button variant={stale ? 'default' : 'ghost'} onclick={refreshPreview}>
                  <RefreshCwIcon />Refresh
                </Button>
              </Tip>
            {/if}
          {/if}
        {/snippet}
      </FramePreview>
    {:else if scripting}
      <div class="flex flex-1 items-center justify-center border text-muted-foreground">
        {running ? 'Running the script…' : "The script failed, so there's no frame to show."}
      </div>
    {:else}
      <div class="flex flex-1 items-center justify-center border text-muted-foreground">
        {infoError ? 'No preview' : 'Opening the source…'}
      </div>
    {/if}
  </div>

  <!-- Drag to resize the side panel (arrow keys too). A focusable separator is a widget in ARIA (the window
       splitter pattern), which Svelte's a11y check doesn't know: it reports its width in pixels. -->
  <!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
  <div
    role="separator"
    aria-orientation="vertical"
    aria-label="Resize the side panel"
    aria-valuenow={panelW}
    aria-valuemin={PANEL_MIN}
    aria-valuemax={Math.max(PANEL_MIN, Math.round(rowW * 0.7))}
    aria-valuetext="{panelW} pixels wide"
    tabindex="0"
    class="group flex w-2 shrink-0 cursor-col-resize touch-none justify-center @max-[44rem]/job-tab:hidden"
    onpointerdown={splitDown}
    onpointermove={splitMove}
    onpointerup={splitUp}
    onpointercancel={splitUp}
    onkeydown={splitKey}
  >
    <div
      class="h-full w-px bg-border transition-colors group-hover:bg-primary group-focus-visible:bg-primary {dragging
        ? 'bg-primary'
        : ''}"
    ></div>
  </div>

  <div
    class="flex shrink-0 flex-col gap-2 @max-[44rem]/job-tab:min-h-[60vh] @max-[44rem]/job-tab:w-full!"
    style="width:{panelW}px"
  >
    <div class="flex items-center justify-between gap-2">
      <Tabs.Root value={vv.panel} onValueChange={(v) => (v === 'script' ? openScript() : (vv.panel = 'settings'))}>
        <Tabs.List aria-label="Side panel">
          <Tabs.Trigger value="settings" class="px-3">Settings</Tabs.Trigger>
          <Tabs.Trigger value="script" class="px-3">Script</Tabs.Trigger>
        </Tabs.List>
      </Tabs.Root>
      <Tip
        class="shrink-0"
        text={layout.videoExpanded ? 'Back to the page (Esc)' : 'Fill the window with the video editor'}
      >
        <Button variant="ghost" onclick={() => (layout.videoExpanded = !layout.videoExpanded)}>
          {#if layout.videoExpanded}<MinimizeIcon />Restore{:else}<MaximizeIcon />Expand{/if}
        </Button>
      </Tip>
    </div>
    {#if vv.panel === 'script'}
      <section class="flex min-h-0 flex-1 flex-col gap-2">
        <div class="flex items-center gap-2">
          <Tip
            text={job.indexed
              ? 'Save the body and run the script (Ctrl+Enter)'
              : 'Index the source first (the preview side)'}
          >
            <Button onclick={run} disabled={running || saving || !job.indexed}>
              <PlayIcon />{running ? 'Running…' : dirty && editable ? 'Save & run' : 'Run'}
            </Button>
          </Tip>
          <Tip text="Copy the whole script (generated head and tail included) to paste into vsedit">
            <Button variant="outline" onclick={copyScript} disabled={!vv.parts}><CopyIcon />Copy</Button>
          </Tip>
          <Tip text="Save the whole script as a .vpy file to open in vsedit">
            <Button variant="outline" onclick={saveScript} disabled={!vv.parts}><DownloadIcon />Save</Button>
          </Tip>
          {#if vv.parts?.custom}
            <Tip
              text="Discards your edits to the script body. The script is built from the crop, resize and filter settings again."
            >
              <Button variant="outline" onclick={useGenerated} disabled={!editable || running}>Back to generated</Button
              >
            </Tip>
          {/if}
          <span class="ml-auto min-w-0 truncate text-xs text-muted-foreground">
            {#if !editable}read-only while {job.status}{:else if dirty}edited, not saved{:else if vv.parts?.custom}custom
              body{:else}generated (editing makes it custom){/if}
          </span>
        </div>
        {#if vv.parts}
          <ScriptEditor
            head={vv.parts.head}
            tail={vv.parts.tail}
            bind:body={vv.body}
            errorLine={vv.checked && !vv.checked.ok ? vv.checked.line : null}
            disabled={!editable}
            onrun={run}
          />
        {:else}
          <div class="flex flex-1 items-center justify-center rounded-lg border text-muted-foreground">
            Loading the script…
          </div>
        {/if}
        {#if vv.checked && !vv.checked.ok}
          {#if vv.checked.hint}<p class="shrink-0 text-sm text-destructive">{vv.checked.hint}</p>{/if}
          <pre
            class="max-h-40 shrink-0 overflow-auto rounded-lg border border-destructive/50 bg-destructive/10 p-2 text-xs whitespace-pre-wrap text-destructive">{vv
              .checked.line
              ? `Line ${vv.checked.line}: `
              : ''}{vv.checked.error}</pre>
        {:else if vv.checked?.ok}
          {@const i = vv.checked.info}
          <div
            class="grid shrink-0 grid-cols-[repeat(auto-fill,minmax(8.5rem,1fr))] gap-x-4 gap-y-1 rounded-lg border bg-card px-3 py-2 text-xs"
          >
            <span class="text-success"><CheckIcon class="mr-1 inline size-3.5 align-[-2px]" />Runs</span>
            <span><span class="text-muted-foreground">Frames</span> <span class="readout">{i.frames}</span></span>
            <span
              ><span class="text-muted-foreground">Size</span> <span class="readout">{i.width}×{i.height}</span></span
            >
            <span><span class="text-muted-foreground">Format</span> <span class="readout">{i.format}</span></span>
            <span
              ><span class="text-muted-foreground">FPS</span>
              <span class="readout">{+i.fps.toFixed(3)} ({i.fps_num}/{i.fps_den})</span></span
            >
            <span
              ><span class="text-muted-foreground">Length</span>
              <span class="readout">{clipLength(i.frames, i.fps_num, i.fps_den)}</span></span
            >
            {#if i.length_warning}<span class="col-span-full text-warning">{i.length_warning}</span>{/if}
          </div>
        {/if}
      </section>
    {:else}
      <aside class="min-h-0 flex-1 space-y-5 overflow-x-hidden overflow-y-auto pr-3 [scrollbar-gutter:stable]">
        <PresetMenu
          kind="video"
          ruleSet={job.rule_set}
          current={video}
          disabled={!editable}
          apply={(data) => {
            video = { ...data, crop: video.crop }
            commit(0)
          }}
        />
        <!-- min-w-0: a fieldset is as wide as its widest content by default, which ran past the panel. -->
        <fieldset disabled={!editable} class="min-w-0 space-y-5">
          {#if fieldScan || interlaced || pulldownFlags}
            {@const v = job.tracks?.video}
            {@const r = fieldScan?.report ?? null}
            <section class="space-y-2">
              <span class="section-label">Scan</span>
              <p class="text-sm">
                {v?.scan_type}{v?.scan_order ? ` · ${v.scan_order}` : ''}
                <span class="text-xs text-muted-foreground">(MediaInfo)</span>
              </p>
              {#if r && fieldScan}
                {@const left = r.order === 'bff' ? r.left_bff : r.left_tff}
                <p class="text-sm font-medium">{fieldScan.summary}</p>
                <p class="text-xs text-muted-foreground">{verdictNote(r)}</p>
                {#if scanCells.length}
                  <div
                    class="flex h-3 w-full gap-px overflow-hidden rounded-sm"
                    role="img"
                    aria-label="Field scan, per second"
                  >
                    {#each scanCells as c, i (i)}
                      <span
                        class="min-w-px flex-1 {c.kind.cell}"
                        title="{Math.floor(c.from / 60)}:{String(Math.floor(c.from % 60)).padStart(2, '0')}: {c.kind
                          .label}"
                      ></span>
                    {/each}
                  </div>
                  <p class="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground">
                    {#each STRIP_KINDS.filter((k) => r.strip.includes(k.id)) as k (k.id)}
                      <span class="inline-flex items-center gap-1"
                        ><span class="size-2 rounded-xs {k.cell}"></span>{k.label}</span
                      >
                    {/each}
                  </p>
                {/if}
                {#if r.order}
                  <p class="text-xs text-muted-foreground">
                    {share(left, r.moving)} of {r.moving} moving frames left combed after field matching ({share(
                      r.combed,
                      r.moving,
                    )} combed as decoded).
                    {#if fieldScan.mismatch}The stream is flagged {r.stream_order === 'bff' ? 'bottom' : 'top'} field first:
                      the scan's chain sets the order it found.{/if}
                  </p>
                {/if}
                {#if r.verdict === 'hybrid' && r.stretches.length}
                  <p class="text-xs text-muted-foreground">
                    Left combed: {stretchTimes(r).join(', ')}{r.stretches.length > 5
                      ? `, and ${r.stretches.length - 5} more`
                      : ''}.
                  </p>
                {/if}
                {#if fieldScan.fix}
                  {#if fieldScan.fix.applied}
                    <p class="text-xs text-muted-foreground">The filter chain has the scan's Field step.</p>
                  {:else}
                    <div class="flex items-start gap-2">
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={video.custom !== null}
                        onclick={() => fieldScan.fix && applyScan(fieldScan.fix)}>Apply</Button
                      >
                      <p class="text-xs text-muted-foreground">{fixChanges(video, fieldScan.fix)}</p>
                    </div>
                  {/if}
                {/if}
              {:else if fieldScan}
                <p class="text-xs text-muted-foreground">
                  The field scan reads every frame after the index and tells telecined film (IVTC) from interlaced video
                  (a deinterlacer){pulldownFlags ? ', with the pulldown flags applied' : ''}.
                </p>
                {#if job.spec.autofield}
                  <p class="text-xs text-muted-foreground">
                    Field: Auto (from the template): the scan's Field step goes in once it's done. A Field step chosen
                    by hand meanwhile wins.
                  </p>
                {/if}
                {#if indexStatus === 'scanning'}
                  {@const p = live?.progress}
                  <div class="flex items-center gap-3 text-xs text-info" aria-label="Field scan progress">
                    <span>Scanning fields…</span>
                    <div class="h-1.5 flex-1 overflow-hidden rounded bg-muted">
                      <div class="h-full bg-info transition-[width]" style="width:{(p?.overall ?? 0) * 100}%"></div>
                    </div>
                    <span class="readout w-10 text-right">{p ? `${(p.overall * 100).toFixed(0)}%` : '…'}</span>
                  </div>
                  <p class="text-xs text-muted-foreground">
                    The job can be edited meanwhile; it can be queued once the scan is done.
                  </p>
                {:else}
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={indexStatus === 'indexing' || indexStatus === 'index-queued'}
                    onclick={indexNow}
                    >{indexStatus === 'indexing'
                      ? 'Indexing first…'
                      : indexStatus === 'index-queued'
                        ? 'Waiting to scan…'
                        : 'Scan fields'}</Button
                  >
                {/if}
              {:else if interlaced}
                <p class="text-xs text-muted-foreground">
                  The source is stored as fields. Add IVTC or a deinterlacer from the Field filters, unless the preview
                  shows no combing.
                </p>
              {:else}
                <p class="text-xs text-muted-foreground">
                  The source has pulldown flags (soft telecine). If parts of it comb, turn on Apply pulldown under
                  Advanced and add IVTC from the Field filters.
                </p>
              {/if}
            </section>
          {/if}
          {#if hdr.length}
            <section class="space-y-1">
              <span class="section-label">HDR</span>
              <p class="text-sm">{hdr.join(' · ')}</p>
              {#if job.tracks?.video?.hdr?.dv_profile}
                {@const dv = job.tracks.video.hdr}
                {#if dv.dv_profile === 5}
                  <p class="text-xs text-muted-foreground">
                    With Encoder › Dolby Vision from the source on, an x265 encode keeps this Dolby Vision as profile 5,
                    and an SVT-AV1-HDR encode as profile 10.0. Its active area follows the crop and resize. The base
                    layer isn't HDR10, so the preview's colors look off (green or purple). The encode's colors play
                    correctly through the RPU.
                  </p>
                {:else if (dv.dv_profile === 8 && dv.dv_compat !== 4) || (dv.dv_profile === 7 && (dv.dv_el === 'MEL' || dv.dv_el === 'FEL'))}
                  <p class="text-xs text-muted-foreground">
                    With Encoder › Dolby Vision from the source on, an x265 encode keeps this Dolby Vision as profile
                    8.1, and an SVT-AV1-HDR encode as profile 10.1. Its active area follows the crop and resize.
                  </p>
                  {#if dv.dv_el === 'FEL'}
                    <p class="text-xs text-muted-foreground">
                      When the Dolby Vision is kept, the FEL's enhancement layer is baked into the picture. The preview
                      then shows the baked picture, and auto-crop reads the base layer.
                    </p>
                  {/if}
                {:else}
                  <p class="text-xs text-muted-foreground">
                    This Dolby Vision ({dv.dv_profile === 7 ? 'profile 7, enhancement layer not read' : '8.4, HLG'})
                    isn't carried into the encode yet.
                  </p>
                {/if}
              {/if}
              {#if job.tracks?.video?.hdr?.hdr10plus}
                <p class="text-xs text-muted-foreground">
                  With Encoder › HDR10+ from the source on, an x265 or SVT-AV1-HDR encode keeps HDR10+. It's left out
                  when a FEL is baked in.
                </p>
              {/if}
            </section>
          {/if}
          <section class="space-y-2 rounded-md" data-filter-section="crop">
            <div class="flex items-center justify-between">
              <span class="section-label">Crop</span>
              <span class="readout text-xs text-muted-foreground">{src ? `${outW}×${outH}` : ''}</span>
            </div>
            <!-- Label, box, label, box: the labels get their own columns, so every box is the same width. -->
            <div class="grid grid-cols-[auto_minmax(0,1fr)_auto_minmax(0,1fr)] items-center gap-2 text-sm">
              {#each SIDES as side (side)}
                <label class="text-muted-foreground capitalize" for="crop-{side}">{side}</label>
                <Input
                  id="crop-{side}"
                  class="w-full"
                  type="number"
                  step="2"
                  min="0"
                  value={video.crop[side]}
                  onchange={(e) => setCrop(side, +(e.target as HTMLInputElement).value)}
                />
              {/each}
            </div>
            <div class="flex gap-2">
              <Tip class="grid flex-1" text={job.indexed ? undefined : 'Index the source first'}>
                <Button variant="outline" onclick={autoCrop} disabled={detecting || !job.indexed}>
                  <WandSparklesIcon />{detecting ? 'Detecting…' : 'Auto-crop'}
                </Button>
              </Tip>
              <Button
                variant="outline"
                onclick={() => {
                  video.crop = { left: 0, top: 0, right: 0, bottom: 0 }
                  cropOrigin = ''
                  vv.cropView = true
                  commit(0)
                }}>Reset</Button
              >
            </div>
            {#if cropOrigin}<p class="text-xs text-muted-foreground">Auto-crop from {cropOrigin}</p>{/if}
          </section>

          <ResizeEditor
            bind:resize={video.resize}
            input={video.custom === null ? resizeIn : null}
            onchange={() => commit()}
          />

          <section class="space-y-2">
            <FilterChain
              bind:filters={video.filters}
              crop={video.crop}
              resize={video.resize}
              disabled={video.custom !== null}
              onchange={() => commit(0)}
            />
            {#if info.output?.length_warning}<p class="text-xs text-warning">{info.output.length_warning}</p>{/if}
            {#if video.custom !== null}
              <p class="text-xs text-warning">
                A custom script body is in use, so crop, resize and filters don't apply.
                <button class="underline underline-offset-2" onclick={openScript}>Edit it</button> ·
                <button class="underline underline-offset-2" onclick={useGenerated}>Back to generated</button>
              </p>
            {/if}
          </section>

          {#if burned}
            <section class="space-y-1" data-filter-section="burn">
              <span class="section-label">Burned-in subtitle</span>
              <p class="text-sm break-words">{burnedName}</p>
              <p class="text-xs text-muted-foreground">{burnedWhere} Choose it in the Subtitles tab.</p>
            </section>
          {/if}

          <!-- counts what isn't the default: a source filter other than FFMS2, Apply pulldown -->
          <Advanced
            area="video"
            title="Advanced"
            count={(video.source_filter === 'ffms2' ? 0 : 1) + (video.pulldown ? 1 : 0)}
          >
            <section class="space-y-2">
              <span class="section-label">Source filter</span>
              <NativeSelect
                class="w-full"
                aria-label="Source filter"
                value={video.source_filter}
                onchange={(e) => {
                  video.source_filter = (e.target as HTMLSelectElement).value as SourceFilter
                  info = { crop: null, output: null }
                  commit(0) // the saved job brings the new filter (and whether it's indexed): the preview follows
                }}
              >
                {#each SOURCE_FILTERS as f (f.id)}<option value={f.id} title={f.title}>{f.label}</option>{/each}
              </NativeSelect>
              <label class="flex items-start gap-2 text-sm">
                <Checkbox
                  class="mt-0.5"
                  checked={video.pulldown}
                  disabled={video.source_filter === 'ffms2' && !video.pulldown}
                  onCheckedChange={(on) => {
                    video.pulldown = on
                    info = { crop: null, output: null }
                    commit(0) // the frames change (29.97 telecined): the preview follows the saved job
                  }}
                />
                <span class="min-w-0">
                  Apply pulldown
                  <span class="block text-xs text-muted-foreground">
                    Repeats fields by the source's pulldown flags (soft telecine), as a player does, so IVTC sees every
                    part telecined. BestSource or L-SMASH Works; FFMS2 can't.
                  </span>
                </span>
              </label>
            </section>
            {#if video.custom === null}
              <Button variant="outline" size="sm" onclick={openScript}>Edit the whole script…</Button>
            {/if}
          </Advanced>
        </fieldset>
      </aside>
    {/if}
  </div>
</div>
