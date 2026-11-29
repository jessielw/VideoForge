// The Tools page's filter row (Batch extract, Header edit): narrow a season's tracks by type, language, format and
// words of the name, then tick every match in every file.
import { languageName } from './format'

export const TRACK_KINDS = ['video', 'audio', 'subtitles']

export const KIND_LABEL: Record<string, string> = {
  video: 'Video',
  audio: 'Audio',
  subtitles: 'Subtitles',
  attachment: 'Attachments',
  chapters: 'Chapters',
  tags: 'Tags',
}

/** What a filter looks at. */
export interface Filterable {
  kind: string
  language: string
  format: string
  name: string
}

/** Every set part has to match ('' is any). */
export interface TrackFilter {
  kind: string
  language: string
  format: string
  name: string // words the name has, ignoring case
}

export const emptyFilter = (): TrackFilter => ({ kind: '', language: '', format: '', name: '' })

export function matchesFilter(item: Filterable, f: TrackFilter): boolean {
  if (f.kind && item.kind !== f.kind) return false
  if (f.language && (!TRACK_KINDS.includes(item.kind) || item.language !== f.language)) return false
  if (f.format && item.format !== f.format) return false
  const words = f.name.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean)
  const name = item.name.toLocaleLowerCase()
  return words.every((w) => name.includes(w))
}

export interface Choice {
  value: string
  label: string
  count: number
}

/** Each value's count, most common first. */
function tally(values: string[], label: (v: string) => string = (v) => v): Choice[] {
  const counts = new Map<string, number>()
  for (const v of values) if (v) counts.set(v, (counts.get(v) ?? 0) + 1)
  return [...counts].map(([value, count]) => ({ value, label: label(value), count })).sort((a, b) => b.count - a.count)
}

export interface FilterChoices {
  kinds: Choice[]
  languages: Choice[]
  formats: Choice[]
  names: Choice[]
}

/** The filter's choices from what the files hold. */
export function filterChoices(items: Filterable[]): FilterChoices {
  const tracks = items.filter((i) => TRACK_KINDS.includes(i.kind))
  return {
    kinds: tally(
      items.map((i) => i.kind),
      (k) => KIND_LABEL[k] ?? k,
    ),
    languages: tally(
      tracks.map((i) => i.language),
      languageName,
    ),
    formats: tally(tracks.map((i) => i.format)),
    names: tally(tracks.map((i) => i.name)),
  }
}

/** Names as a person reads them: E2 before E10, ignoring case. */
export const byName = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })
