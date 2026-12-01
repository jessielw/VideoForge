// Tools › Batch index's state, kept while the app is open (another page and back keeps the list): the sources
// added and the indexes each has, the source filters to build (remembered in this browser), and the server's
// run, which arrives as "batch-index" events (state.svelte.ts).
import { toast } from 'svelte-sonner'
import { api } from './api'
import { basename, plural } from './format'
import { byName } from './trackFilter'
import type { IndexSource, IndexState, SourceFilter } from './types'

const OPTIONS_KEY = 'videoforge.batchIndex'

export const INDEX_FILTERS: { id: SourceFilter; label: string; title: string }[] = [
  { id: 'ffms2', label: 'FFMS2', title: 'Quick to index; the default' },
  {
    id: 'bestsource',
    label: 'BestSource',
    title: 'Exact seeking; its index decodes the whole video, so it takes longest',
  },
  { id: 'lsmash', label: 'L-SMASH', title: 'L-SMASH Works' },
]
export const filterLabel = (id: SourceFilter) => INDEX_FILTERS.find((f) => f.id === id)?.label ?? id

function loadOptions(): { filters: SourceFilter[]; replace: boolean } {
  try {
    const v = JSON.parse(localStorage.getItem(OPTIONS_KEY) ?? '{}')
    const known = new Set(INDEX_FILTERS.map((f) => f.id))
    const filters = Array.isArray(v.filters) ? v.filters.filter((f: SourceFilter) => known.has(f)) : []
    return { filters: filters.length ? filters : ['ffms2'], replace: v.replace === true }
  } catch {
    return { filters: ['ffms2'], replace: false }
  }
}

class IndexStore {
  files = $state<IndexSource[]>([])
  listing = $state(0) // list calls in flight
  run = $state<IndexState>({ running: false, filters: [], files: [] })

  #options = loadOptions()
  filters = $state<SourceFilter[]>(this.#options.filters)
  replace = $state(this.#options.replace)
  #loaded = false

  /** Sources with an index to build: one of the chosen filters missing (all of them, replacing). */
  toBuild = $derived(
    this.replace
      ? this.files.length
      : this.files.filter((f) => this.filters.some((x) => !f.indexed.includes(x))).length,
  )

  setFilter(id: SourceFilter, on: boolean): void {
    const rest = this.filters.filter((f) => f !== id)
    // in the list's order, so a batch builds the quick ones first
    this.filters = INDEX_FILTERS.map((f) => f.id).filter((f) => (f === id ? on : rest.includes(f)))
  }

  saveOptions(): void {
    localStorage.setItem(OPTIONS_KEY, JSON.stringify({ filters: this.filters, replace: this.replace }))
  }

  async add(paths: string[]): Promise<void> {
    if (!paths.length) return
    this.listing++
    try {
      const r = await api.indexList(paths)
      const known = new Set(this.files.map((f) => f.path.toLowerCase()))
      const fresh = r.files.filter((f) => !known.has(f.path.toLowerCase()))
      this.files = [...this.files, ...fresh].sort((a, b) => byName.compare(a.path, b.path))
      const left = r.left.map((l) => `${basename(l.path) || l.path}: ${l.reason}`)
      if (left.length) toast.warning("Some paths weren't added", { description: left.join('\n') })
    } catch (e) {
      toast.error("Couldn't list the files", { description: e instanceof Error ? e.message : String(e) })
    } finally {
      this.listing--
    }
  }

  /** Whether the file can leave the list now: not while the batch is indexing it. */
  removable(path: string): boolean {
    return this.runOf(path)?.status !== 'running'
  }

  /** Off the list; a file still waiting in the running batch is taken out of it too. */
  async remove(path: string): Promise<void> {
    if (this.run.running && this.runOf(path)?.status === 'queued') {
      try {
        this.run = await api.indexDrop(path)
      } catch (e) {
        toast.error("Couldn't take it out of the batch", { description: e instanceof Error ? e.message : String(e) })
        return
      }
    }
    this.files = this.files.filter((f) => f.path !== path)
  }

  clear(): void {
    this.files = []
  }

  async start(): Promise<void> {
    try {
      const paths = this.files.map((f) => f.path)
      this.apply(await api.indexRun({ paths, filters: this.filters, replace: this.replace }))
    } catch (e) {
      toast.error("Couldn't start the batch index", { description: e instanceof Error ? e.message : String(e) })
    }
  }

  async cancel(): Promise<void> {
    try {
      this.apply(await api.indexCancel())
    } catch (e) {
      toast.error("Couldn't cancel", { description: e instanceof Error ? e.message : String(e) })
    }
  }

  /** The run's state once per page load (later ones come as events). */
  async load(): Promise<void> {
    if (this.#loaded) return
    this.#loaded = true
    try {
      const state = await api.indexState()
      // a page opened since the batch began (a reload, another browser): its list is the batch's files
      if (!this.files.length && state.files.length) {
        const paths = state.files.map((r) => r.path)
        const listed = await api.indexList(paths).catch(() => null)
        this.files = listed?.files ?? paths.map((path) => ({ path, indexed: [] }))
        if (state.running && state.filters.length) this.filters = state.filters
      }
      this.apply(state)
    } catch {
      this.#loaded = false
    }
  }

  /** The server's state; a file that finished shows its new indexes, and a run that just ended says how it went. */
  apply(state: IndexState): void {
    const ended = this.run.running && !state.running
    for (const r of state.files) {
      if (r.status !== 'done' || !r.built.length) continue
      const f = this.files.find((x) => x.path === r.path)
      if (f && r.built.some((b) => !f.indexed.includes(b))) f.indexed = [...new Set([...f.indexed, ...r.built])]
    }
    this.run = state
    if (!ended) return
    const files = state.files
    const done = files.filter((f) => f.status === 'done').length
    const skipped = files.filter((f) => f.status === 'skipped')
    const failed = files.filter((f) => f.status === 'failed')
    const description = [
      `${plural(done, 'file')} indexed`,
      ...[...failed, ...skipped].map((f) => `${basename(f.path)}: ${f.error}`),
    ].join('\n')
    if (failed.length) toast.error(`Batch index: ${plural(failed.length, 'file')} failed`, { description })
    else if (files.some((f) => f.status === 'canceled')) toast.info('Batch index canceled', { description })
    else if (skipped.length) toast.warning(`Batch index: ${plural(skipped.length, 'file')} skipped`, { description })
    else toast.success('Batch index finished', { description: `${description}. Their jobs open at once.` })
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

export const indexTool = new IndexStore()
