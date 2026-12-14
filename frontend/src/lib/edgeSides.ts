// A filter step's per-side widths (the edge filters: FillBorders, EdgeFixer, bbmod...), read from and
// written back into its lines, so they can be set in boxes instead of in the script.

export const EDGE_SIDES = ['left', 'top', 'right', 'bottom'] as const
export type EdgeSide = (typeof EDGE_SIDES)[number]
export type EdgeWidths = Record<EdgeSide, number>

const at = (side: EdgeSide) => new RegExp(`\\b${side}\\s*=`, 'g')
const value = (side: EdgeSide) => new RegExp(`(\\b${side}\\s*=\\s*)(\\d+)\\b`)

// The widths, or null unless each side is set once, to a whole number (anything else is left to the script).
export function readSides(script: string): EdgeWidths | null {
  const out = {} as EdgeWidths
  for (const side of EDGE_SIDES) {
    if ((script.match(at(side)) ?? []).length !== 1) return null
    const m = script.match(value(side))
    if (!m) return null
    out[side] = +m[2]
  }
  return out
}

// The lines with one side's width changed (unchanged if the side isn't one readSides reads).
export function writeSide(script: string, side: EdgeSide, width: number): string {
  if (!readSides(script)) return script
  const n = Math.max(0, Math.round(width) || 0)
  return script.replace(value(side), `$1${n}`)
}

// Short readout of the sides set: 'L2 R2', or 'none' when all are 0.
export function sidesLabel(w: EdgeWidths): string {
  const set = EDGE_SIDES.filter((s) => w[s]).map((s) => `${s[0].toUpperCase()}${w[s]}`)
  return set.length ? set.join(' ') : 'none'
}
