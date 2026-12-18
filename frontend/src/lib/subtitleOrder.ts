// Sorting the subtitle tracks in one click (the track editor's Sort menu): the languages listed first
// (Settings -> Jobs -> Subtitle sort, e.g. English) lead, in that list's order, then the rest A-Z by
// language name (a region with its language: en-US as English) or by title. A track with no title
// sorts by its language name; tracks without a language ("und") go last. Equal keys keep their
// current order, so English, English (SDH) and English (Forced) stay as they were.
import { languageName } from './format.ts'

export type SortBy = 'language' | 'title'

export interface Sortable {
  language: string // the track's language as it will be written (the user's override, else the rule set's)
  title: string // likewise its title
}

// "en" matches en-US too; a region or script ("es-419") only itself. Case doesn't matter.
export function languageMatches(language: string, wanted: string): boolean {
  const l = language.trim().toLowerCase()
  const w = wanted.trim().toLowerCase()
  if (!w) return false
  return w.includes('-') ? l === w : l.split('-')[0] === w
}

const UNKNOWN = new Set(['', 'und', 'mis', 'mul', 'zxx'])

export function sortSubtitles<T>(tracks: T[], by: SortBy, first: string[], of: (t: T) => Sortable): T[] {
  const pins = first.filter((w) => w.trim())
  const collator = new Intl.Collator(undefined, { sensitivity: 'base', numeric: true })
  const keyed = tracks.map((t, i) => {
    const { language, title } = of(t)
    const pin = pins.findIndex((w) => languageMatches(language, w))
    const name = languageName(language.trim().split('-')[0]) // en-US with English, not as American English
    return {
      t,
      i,
      pin: pin < 0 ? pins.length : pin,
      unknown: UNKNOWN.has(language.trim().toLowerCase()),
      key: by === 'title' ? title.trim() || name : name,
    }
  })
  keyed.sort((a, b) => a.pin - b.pin || +a.unknown - +b.unknown || collator.compare(a.key, b.key) || a.i - b.i)
  return keyed.map((k) => k.t)
}
