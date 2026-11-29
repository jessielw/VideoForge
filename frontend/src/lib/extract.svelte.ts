// Tools › Batch extract's state, kept while the app is open (another page and back keeps the list): the files
// added and what each holds, what's ticked, the output options (remembered in this browser), and the server's
// run, which arrives as "extract" events (state.svelte.ts).
import { toast } from 'svelte-sonner'
import { SvelteSet } from 'svelte/reactivity'
import { api } from './api'
import { basename, languageName, plural } from './format'
import type { ExtractItem, ExtractKind, ExtractSource, ExtractState } from './types'

const OPTIONS_KEY = 'videoforge.extract'

export const KIND_LABEL: Record<ExtractKind, string> = {
  video: 'Video',
  audio: 'Audio',
  subtitles: 'Subtitles',
  attachment: 'Attachments',
  chapters: 'Chapters',
  tags: 'Tags',
}
const TRACK_KINDS: ExtractKind[] = ['video', 'audio', 'subtitles']

/** Whether an item can be written at all (a track of a codec mkvextract has no file for can't). */
export const extractable = (item: ExtractItem): boolean => !TRACK_KINDS.includes(item.kind) || !!item.suffix

/** What the filter row narrows to: every set part has to match. */
export interface ExtractFilter {
  kind: ExtractKind | ''
  language: string
  format: string
  name: string // words the track or attachment name has, ignoring case
}

const pick = (path: string, key: string) => `${path}\n${key}`
const byName = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })

function matches(item: ExtractItem, f: ExtractFilter): boolean {
  if (!extractable(item)) return false
  if (f.kind && item.kind !== f.kind) return false
  if (f.language && (!TRACK_KINDS.includes(item.kind) || item.language !== f.language)) return false
  if (f.format && item.format !== f.format) return false
  const words = f.name.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean)
  const name = item.name.toLocaleLowerCase()
  return words.every((w) => name.includes(w))
}

/** Each value's count over the files, most common first: the filter's choices. */
function tally(values: string[]): { value: string; count: number }[] {
  const counts = new Map<string, number>()
  for (const v of values) if (v) counts.set(v, (counts.get(v) ?? 0) + 1)
  return [...counts].map(([value, count]) => ({ value, count })).sort((a, b) => b.count - a.count)
}

function loadOptions(): { where: 'source' | 'folder'; folder: string; chapters: 'xml' | 'ogm'; overwrite: boolean } {
  const fallback = { where: 'source' as const, folder: '', chapters: 'xml' as const, overwrite: false }
  try {
    const v = JSON.parse(localStorage.getItem(OPTIONS_KEY) ?? '{}')
    return {
      where: v.where === 'folder' ? 'folder' : 'source',
      folder: typeof v.folder === 'string' ? v.folder : '',
      chapters: v.chapters === 'ogm' ? 'ogm' : 'xml',
      overwrite: v.overwrite === true,
    }
  } catch {
    return fallback
  }
}

class ExtractStore {
  files = $state<ExtractSource[]>([])
  picked = new SvelteSet<string>()
  identifying = $state(0) // identify calls in flight
  run = $state<ExtractState>({ running: false, folder: null, files: [] })
  filter = $state<ExtractFilter>({ kind: '', language: '', format: '', name: '' })

  #options = loadOptions()
  where = $state(this.#options.where)
  folder = $state(this.#options.folder)
  chapters = $state(this.#options.chapters)
  overwrite = $state(this.#options.overwrite)
  #loaded = false

  /** The filter's choices from what the files hold. */
  choices = $derived.by(() => {
    const items = this.files.flatMap((f) => f.items).filter(extractable)
    const tracks = items.filter((i) => TRACK_KINDS.includes(i.kind))
    return {
      kinds: tally(items.map((i) => i.kind)) as { value: ExtractKind; count: number }[],
      languages: tally(tracks.map((i) => i.language)).map((l) => ({ ...l, label: languageName(l.value) })),
      formats: tally(tracks.map((i) => i.format)),
      names: tally(tracks.map((i) => i.name)),
    }
  })

  /** The [path, key] pairs the filter matches. */
  matching = $derived.by(() =>
    this.files.flatMap((f) => f.items.filter((i) => matches(i, this.filter)).map((i) => pick(f.path, i.key))),
  )

  /** What Extract sends: each file's ticked keys, in the file's order. */
  chosen = $derived.by(() =>
    this.files
      .map((f) => ({
        path: f.path,
        keys: f.items.filter((i) => this.picked.has(pick(f.path, i.key))).map((i) => i.key),
      }))
      .filter((f) => f.keys.length),
  )

  /** Ticked tracks mkvextract reads the whole file for. */
  fullReads = $derived.by(() =>
    this.files.reduce(
      (n, f) => n + f.items.filter((i) => i.full_read && this.picked.has(pick(f.path, i.key))).length,
      0,
    ),
  )

  isPicked(path: string, key: string): boolean {
    return this.picked.has(pick(path, key))
  }

  toggle(path: string, key: string, on = !this.isPicked(path, key)): void {
    if (on) this.picked.add(pick(path, key))
    else this.picked.delete(pick(path, key))
  }

  /** Every extractable item of one file on or off. */
  setFile(path: string, on: boolean): void {
    const file = this.files.find((f) => f.path === path)
    for (const i of file?.items.filter(extractable) ?? []) this.toggle(path, i.key, on)
  }

  /** Tick (or untick) what the filter matches. */
  applyFilter(on: boolean): void {
    for (const p of this.matching) {
      if (on) this.picked.add(p)
      else this.picked.delete(p)
    }
  }

  clearPicks(): void {
    this.picked.clear()
  }

  async add(paths: string[]): Promise<void> {
    if (!paths.length) return
    this.identifying++
    try {
      const r = await api.extractIdentify(paths)
      const known = new Set(this.files.map((f) => f.path.toLowerCase()))
      const fresh = r.files.filter((f) => !known.has(f.path.toLowerCase()))
      this.files = [...this.files, ...fresh].sort((a, b) => byName.compare(basename(a.path), basename(b.path)))
      const failed = fresh.filter((f) => f.error)
      const left = [...r.left.map((l) => `${basename(l.path) || l.path}: ${l.reason}`), ...failed.map((f) => f.error)]
      if (left.length) toast.warning("Some paths weren't added", { description: left.join('\n') })
    } catch (e) {
      toast.error("Couldn't read the files", { description: e instanceof Error ? e.message : String(e) })
    } finally {
      this.identifying--
    }
  }

  remove(path: string): void {
    this.files = this.files.filter((f) => f.path !== path)
    for (const p of [...this.picked]) if (p.startsWith(`${path}\n`)) this.picked.delete(p)
  }

  clear(): void {
    this.files = []
    this.picked.clear()
  }

  saveOptions(): void {
    const v = { where: this.where, folder: this.folder, chapters: this.chapters, overwrite: this.overwrite }
    localStorage.setItem(OPTIONS_KEY, JSON.stringify(v))
  }

  async start(): Promise<void> {
    try {
      this.apply(
        await api.extractRun({
          files: this.chosen,
          folder: this.where === 'folder' ? this.folder : null,
          chapters: this.chapters,
          overwrite: this.overwrite,
        }),
      )
    } catch (e) {
      toast.error("Couldn't start the extract", { description: e instanceof Error ? e.message : String(e) })
    }
  }

  async cancel(): Promise<void> {
    try {
      this.apply(await api.extractCancel())
    } catch (e) {
      toast.error("Couldn't cancel", { description: e instanceof Error ? e.message : String(e) })
    }
  }

  /** The run's state once per page load (later ones come as events). */
  async load(): Promise<void> {
    if (this.#loaded) return
    this.#loaded = true
    try {
      this.apply(await api.extractState())
    } catch {
      this.#loaded = false
    }
  }

  /** The server's state; a run that just ended says how it went. */
  apply(state: ExtractState): void {
    const ended = this.run.running && !state.running
    this.run = state
    if (!ended) return
    const files = state.files
    const written = files.reduce((n, f) => n + f.written.length, 0)
    const failed = files.filter((f) => f.status === 'failed')
    const canceled = files.some((f) => f.status === 'canceled')
    const description = [
      plural(written, 'file') + ' written',
      ...failed.map((f) => `${basename(f.path)}: ${f.error}`),
    ].join('\n')
    if (failed.length) toast.error(`Batch extract: ${plural(failed.length, 'file')} failed`, { description })
    else if (canceled) toast.info('Batch extract canceled', { description })
    else toast.success('Batch extract finished', { description })
  }

  /** The run's state of a file in the list, when it's in the last batch. */
  runOf(path: string) {
    return this.run.files.find((f) => f.path === path)
  }

  /** The whole batch's progress, 0..1. */
  progress = $derived.by(() => {
    const files = this.run.files
    if (!files.length) return 0
    const done = files.filter((f) => f.status !== 'queued' && f.status !== 'running').length
    const running = files.find((f) => f.status === 'running')
    return (done + (running?.fraction ?? 0)) / files.length
  })
}

export const extractTool = new ExtractStore()
