// Tools › Batch extract's state, kept while the app is open (another page and back keeps the list): the files
// added and what each holds, what's ticked, the output options (kept in the active profile), and the server's
// run, which arrives as "extract" events (state.svelte.ts).
import { toast } from 'svelte-sonner'
import { SvelteSet } from 'svelte/reactivity'
import { api } from './api'
import { basename, plural } from './format'
import { saves } from './saves'
import { byName, emptyFilter, filterChoices, matchesFilter, TRACK_KINDS, type TrackFilter } from './trackFilter'
import type { ExtractItem, ExtractOptions, ExtractSource, ExtractState } from './types'

const OLD_OPTIONS_KEY = 'videoforge.extract'

/** Whether an item can be written at all (a track of a codec mkvextract has no file for can't). */
export const extractable = (item: ExtractItem): boolean => !TRACK_KINDS.includes(item.kind) || !!item.suffix

const pick = (path: string, key: string) => `${path}
${key}`

// The options as they were kept in this browser, before each profile had its own; null when there are none.
function browserOptions(): ExtractOptions | null {
  try {
    const v = JSON.parse(localStorage.getItem(OLD_OPTIONS_KEY) ?? 'null')
    if (!v || typeof v !== 'object') return null
    return {
      where: v.where === 'folder' ? 'folder' : 'source',
      folder: typeof v.folder === 'string' ? v.folder : '',
      chapters: v.chapters === 'ogm' ? 'ogm' : 'xml',
      overwrite: v.overwrite === true,
    }
  } catch {
    return null
  }
}

function forgetBrowserOptions(): void {
  try {
    localStorage.removeItem(OLD_OPTIONS_KEY)
  } catch {
    /* storage blocked: nothing was kept */
  }
}

const DEFAULTS: ExtractOptions = { where: 'source', folder: '', chapters: 'xml', overwrite: false }

class ExtractStore {
  files = $state<ExtractSource[]>([])
  picked = new SvelteSet<string>()
  identifying = $state(0) // identify calls in flight
  run = $state<ExtractState>({ running: false, folder: null, files: [] })
  filter = $state<TrackFilter>(emptyFilter())

  where = $state(DEFAULTS.where)
  folder = $state(DEFAULTS.folder)
  chapters = $state(DEFAULTS.chapters)
  overwrite = $state(DEFAULTS.overwrite)
  #saved: string | null = null // the options the profile has, or is being sent; null until they're read
  #waiting = false // a save is queued but not sent: it takes any later change along
  #loaded = false

  /** The filter's choices from what the files hold. */
  choices = $derived(filterChoices(this.files.flatMap((f) => f.items).filter(extractable)))

  /** The [path, key] pairs the filter matches. */
  matching = $derived.by(() =>
    this.files.flatMap((f) =>
      f.items.filter((i) => extractable(i) && matchesFilter(i, this.filter)).map((i) => pick(f.path, i.key)),
    ),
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

  get #options(): ExtractOptions {
    return { where: this.where, folder: this.folder, chapters: this.chapters, overwrite: this.overwrite }
  }

  /** The active profile's options, read each time the tool opens: the profile may have been switched since. */
  async loadOptions(): Promise<void> {
    this.#saved = null
    try {
      await saves.flush() // a change just made here is in the reply
      const { extract_options: own } = await api.settings()
      this.#saved = JSON.stringify(own ?? DEFAULTS)
      if (own) forgetBrowserOptions()
      // none chosen in this profile: the ones this browser had become its (saveOptions sees that they differ)
      Object.assign(this, own ?? browserOptions() ?? DEFAULTS)
    } catch (e) {
      toast.error("Couldn't read the output options", { description: e instanceof Error ? e.message : String(e) })
    }
  }

  /** Save the options when they aren't what the profile has. */
  saveOptions(): void {
    const now = JSON.stringify(this.#options)
    if (this.#saved === null || now === this.#saved) return
    this.#saved = now
    if (this.#waiting) return
    this.#waiting = true
    saves
      .add(() => {
        this.#waiting = false
        return api.saveSettings({ extract_options: this.#options })
      })
      .then(forgetBrowserOptions)
      .catch(() => {
        this.#waiting = false
        return this.loadOptions() // the unsaved change was discarded: back to the profile's
      })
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
