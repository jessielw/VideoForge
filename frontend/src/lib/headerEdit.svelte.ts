// Tools › Header edit's state, kept while the app is open: the files added (each one's title and tracks), what's
// ticked, the changes staged so far (only what differs from the file), the edit form, and the write's progress.
// Nothing reaches a file until Write: then each changed file gets one mkvpropedit call, a few at once.
import { toast } from 'svelte-sonner'
import { SvelteSet } from 'svelte/reactivity'
import { api } from './api'
import { basename, plural, subtitleName } from './format'
import { byName, emptyFilter, filterChoices, matchesFilter, type TrackFilter } from './trackFilter'
import type { HeaderChange, HeaderFile, HeaderFlag, HeaderTrack } from './types'

export const FLAGS: { flag: HeaderFlag; label: string; short: string }[] = [
  { flag: 'default', label: 'Default', short: 'Default' },
  { flag: 'forced', label: 'Forced', short: 'Forced' },
  { flag: 'hearing_impaired', label: 'Hearing impaired (SDH)', short: 'SDH' },
  { flag: 'commentary', label: 'Commentary', short: 'Commentary' },
  { flag: 'original', label: 'Original language', short: 'Original' },
  { flag: 'visual_impaired', label: 'Visual impaired', short: 'Visual impaired' },
  { flag: 'text_descriptions', label: 'Text descriptions', short: 'Text descriptions' },
  { flag: 'enabled', label: 'Enabled', short: 'Enabled' },
]

const WRITE_AT_ONCE = 3

/** A track's staged change: only what differs from the file. */
export interface TrackChange {
  name?: string
  language?: string
  flags?: Partial<Record<HeaderFlag, boolean>>
}

export type FlagAction = 'keep' | 'on' | 'off' | 'only' // only: on here, off for the file's other tracks of its type
export interface EditForm {
  name: 'keep' | 'set' | 'clear' | 'auto' // auto: from language and flags ("English (Forced)")
  nameText: string
  language: string // '' keeps it
  flags: Record<HeaderFlag, FlagAction>
}

export type TitleAction = 'keep' | 'file' | 'clear' | 'set'

const emptyForm = (): EditForm => ({
  name: 'keep',
  nameText: '',
  language: '',
  flags: Object.fromEntries(FLAGS.map((f) => [f.flag, 'keep'])) as Record<HeaderFlag, FlagAction>,
})

const key = (path: string, number: number) => `${path}\n${number}`

/** A track's values with its staged change on top. */
export interface Effective {
  name: string
  language: string
  flags: Record<HeaderFlag, boolean>
}

class HeaderStore {
  files = $state<HeaderFile[]>([])
  picked = new SvelteSet<string>()
  changes = $state<Record<string, TrackChange>>({}) // path\nnumber -> change
  titles = $state<Record<string, string>>({}) // path -> new title ('' takes it away)
  errors = $state<Record<string, string>>({}) // path -> why its write failed
  filter = $state<TrackFilter>(emptyFilter())
  form = $state<EditForm>(emptyForm())
  titleAction = $state<TitleAction>('keep')
  titleText = $state('')
  reading = $state(0)
  writing = $state<{ done: number; total: number } | null>(null)

  choices = $derived(filterChoices(this.files.flatMap((f) => f.tracks)))
  matching = $derived(
    this.files.flatMap((f) => f.tracks.filter((t) => matchesFilter(t, this.filter)).map((t) => key(f.path, t.number))),
  )
  /** Files with something staged, in list order. */
  changedFiles = $derived(
    this.files.filter((f) => f.path in this.titles || f.tracks.some((t) => key(f.path, t.number) in this.changes)),
  )
  changeCount = $derived(Object.keys(this.changes).length + Object.keys(this.titles).length)

  isPicked(path: string, number: number): boolean {
    return this.picked.has(key(path, number))
  }

  toggle(path: string, number: number, on = !this.isPicked(path, number)): void {
    if (on) this.picked.add(key(path, number))
    else this.picked.delete(key(path, number))
  }

  setFile(path: string, on: boolean): void {
    for (const t of this.files.find((f) => f.path === path)?.tracks ?? []) this.toggle(path, t.number, on)
  }

  applyFilter(on: boolean): void {
    for (const k of this.matching) {
      if (on) this.picked.add(k)
      else this.picked.delete(k)
    }
  }

  clearPicks(): void {
    this.picked.clear()
  }

  change(path: string, number: number): TrackChange | undefined {
    return this.changes[key(path, number)]
  }

  effective(path: string, t: HeaderTrack): Effective {
    const c = this.changes[key(path, t.number)]
    return {
      name: c?.name ?? t.name,
      language: c?.language ?? t.language,
      flags: { ...t.flags, ...c?.flags },
    }
  }

  title(f: HeaderFile): string {
    return this.titles[f.path] ?? f.title
  }

  /** Stage values for a track, keeping only what differs from the file. */
  stage(path: string, t: HeaderTrack, next: Effective): void {
    const c: TrackChange = {}
    if (next.name !== t.name) c.name = next.name
    if (next.language.toLowerCase() !== t.language.toLowerCase()) c.language = next.language
    const flags = Object.fromEntries(
      FLAGS.filter(({ flag }) => next.flags[flag] !== t.flags[flag]).map(({ flag }) => [flag, next.flags[flag]]),
    )
    if (Object.keys(flags).length) c.flags = flags
    const k = key(path, t.number)
    if (Object.keys(c).length) this.changes[k] = c
    else delete this.changes[k]
  }

  setTitle(f: HeaderFile, title: string): void {
    if (title === f.title) delete this.titles[f.path]
    else this.titles[f.path] = title
  }

  /** The form on every ticked track: language and flags first, then the name (auto reads them). */
  applyForm(): number {
    const form = this.form
    let n = 0
    for (const f of this.files) {
      const ticked = f.tracks.filter((t) => this.isPicked(f.path, t.number))
      for (const t of ticked) {
        const next = this.effective(f.path, t)
        if (form.language) next.language = form.language
        for (const { flag } of FLAGS) {
          const action = form.flags[flag]
          if (action === 'on' || action === 'only') next.flags[flag] = true
          else if (action === 'off') next.flags[flag] = false
        }
        if (form.name === 'set') next.name = form.nameText.trim()
        else if (form.name === 'clear') next.name = ''
        else if (form.name === 'auto' && t.kind !== 'video') next.name = subtitleName(next.language, next.flags)
        this.stage(f.path, t, next)
        n++
      }
      // "Only these": the file's other tracks of the same type lose the flag
      for (const { flag } of FLAGS) {
        if (form.flags[flag] !== 'only') continue
        const kinds = new Set(ticked.map((t) => t.kind))
        for (const t of f.tracks) {
          if (!kinds.has(t.kind) || this.isPicked(f.path, t.number)) continue
          const next = this.effective(f.path, t)
          next.flags[flag] = false
          this.stage(f.path, t, next)
        }
      }
    }
    return n
  }

  resetForm(): void {
    this.form = emptyForm()
  }

  /** The title action on every file in the list. */
  applyTitles(): void {
    for (const f of this.files) {
      if (this.titleAction === 'file') this.setTitle(f, basename(f.path).replace(/\.[^.]+$/, ''))
      else if (this.titleAction === 'clear') this.setTitle(f, '')
      else if (this.titleAction === 'set') this.setTitle(f, this.titleText.trim())
    }
  }

  /** Drop the staged changes of one file, or of every file. */
  discard(path?: string): void {
    for (const k of Object.keys(this.changes)) if (!path || k.startsWith(`${path}\n`)) delete this.changes[k]
    for (const p of Object.keys(this.titles)) if (!path || p === path) delete this.titles[p]
  }

  async add(paths: string[]): Promise<void> {
    if (!paths.length) return
    this.reading++
    try {
      const r = await api.headerRead(paths)
      const known = new Set(this.files.map((f) => f.path.toLowerCase()))
      const fresh = r.files.filter((f) => !known.has(f.path.toLowerCase()))
      this.files = [...this.files, ...fresh].sort((a, b) => byName.compare(basename(a.path), basename(b.path)))
      const left = [
        ...r.left.map((l) => `${basename(l.path) || l.path}: ${l.reason}`),
        ...fresh.filter((f) => f.error).map((f) => f.error),
      ]
      if (left.length) toast.warning("Some paths weren't added", { description: left.join('\n') })
    } catch (e) {
      toast.error("Couldn't read the files", { description: e instanceof Error ? e.message : String(e) })
    } finally {
      this.reading--
    }
  }

  remove(path: string): void {
    this.discard(path)
    delete this.errors[path]
    this.files = this.files.filter((f) => f.path !== path)
    for (const k of [...this.picked]) if (k.startsWith(`${path}\n`)) this.picked.delete(k)
  }

  clear(): void {
    this.discard()
    this.errors = {}
    this.files = []
    this.picked.clear()
  }

  #request(f: HeaderFile): HeaderChange {
    const tracks = f.tracks.flatMap((t) => {
      const c = this.changes[key(f.path, t.number)]
      return c ? [{ number: t.number, kind: t.kind, ...c }] : []
    })
    return { path: f.path, ...(f.path in this.titles ? { title: this.titles[f.path] } : {}), tracks }
  }

  /** Every changed file through mkvpropedit, a few at once; a written file is read back into the list. */
  async write(): Promise<void> {
    const todo = [...this.changedFiles]
    if (!todo.length || this.writing) return
    this.writing = { done: 0, total: todo.length }
    let failed = 0
    const next = async () => {
      for (let f = todo.shift(); f; f = todo.shift()) {
        const path = f.path
        try {
          const header = await api.headerWrite(this.#request(f))
          this.discard(path)
          delete this.errors[path]
          this.files = this.files.map((x) => (x.path === path ? header : x))
        } catch (e) {
          failed++
          this.errors[path] = e instanceof Error ? e.message : String(e)
        }
        if (this.writing) this.writing.done++
      }
    }
    await Promise.all(Array.from({ length: WRITE_AT_ONCE }, next))
    const total = this.writing.total
    this.writing = null
    if (failed) toast.error(`${plural(failed, 'file')} not written`, { description: 'Each one says why.' })
    else toast.success(`${plural(total, 'file')} written`)
  }
}

export const headerTool = new HeaderStore()
