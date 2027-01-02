// The Optimizer tab's rows: every encode a settings optimizer run made, and what became of it.
import type { OptimizeMeasurement, OptimizeResult } from './types'

export type Order = 'tried' | 'size'

// unseen: what its settings did on scenes the tries didn't see; null: not checked there
export type TryRow = OptimizeMeasurement & { number: number; unseen: boolean | null }

const recipe = (m: OptimizeMeasurement) => JSON.stringify([m.options, m.result.crf])

/** 'size': the ones that reach the target on the sample, smallest first, then the rest in the order tried. */
export function tryRows(r: OptimizeResult, order: Order): TryRow[] {
  const all = r.measurements ?? []
  const checks = new Map(all.filter((m) => m.check).map((m) => [recipe(m), m.passed]))
  const rows = all.map((m, i) => ({ ...m, number: i + 1, unseen: checks.get(recipe(m)) ?? null }))
  if (order === 'tried') return rows
  const fits = (m: TryRow) => m.passed && !m.check
  return [
    ...rows.filter(fits).sort((a, b) => (a.result.kbps ?? Infinity) - (b.result.kbps ?? Infinity)),
    ...rows.filter((m) => !fits(m)),
  ]
}

/** What the encode was: "Your settings", "aq-mode 3", "The result". */
export function tryName(m: OptimizeMeasurement): string {
  return m.phase === 'baseline' ? 'Your settings' : m.phase === 'variant' ? m.label : 'The result'
}

/** Why a change was kept or not: "Not kept: 1.2% larger". '' for an encode that wasn't a change. */
export function tryReason(m: OptimizeMeasurement, r: OptimizeResult): string {
  if (m.decision === 'retune') return 'Tried again at another CRF'
  if (!m.decision || m.gain == null) return ''
  const size = `${(100 * Math.abs(m.gain)).toFixed(1)}% ${m.gain >= 0 ? 'smaller' : 'larger'}`
  if (m.decision === 'kept') return `Kept: ${size}`
  if (m.decision === 'grain-loss') return `Not kept: ${size}, but ${Math.round(100 * (m.grain ?? 0))}% of the grain`
  return m.gain > 0 ? `Not kept: only ${size}, and ${+(100 * r.gain).toFixed(2)}% is needed` : `Not kept: ${size}`
}

/** What to say when a result makes a larger video than the source's own; '' otherwise, or when a size isn't known. */
export function overSource(mb: number | null | undefined, sourceBytes: number | null | undefined): string {
  if (!mb || !sourceBytes || mb * 1e6 <= sourceBytes) return ''
  return `That's about ${(mb / 1000).toFixed(1)} GB for the whole video, larger than the source's ${(sourceBytes / 1e9).toFixed(1)} GB.`
}
