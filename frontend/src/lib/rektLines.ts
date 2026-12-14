// rektlvls' lines (awsmfunc's rekt package): the rows and columns it brightens or darkens, read from and
// written back into its rownum/rowval/colnum/colval lists, so they can be set in boxes instead of in the script.
// A line is a side and how far in it is (1 = the outermost), as rektlvls counts rows from the top (0, 1, ...)
// or the bottom (-1, -2, ...), and columns from the left or the right.

export type RektSide = 'top' | 'bottom' | 'left' | 'right'
export const REKT_SIDES: RektSide[] = ['top', 'bottom', 'left', 'right']
export interface RektLine {
  side: RektSide
  line: number // 1 = the edge row or column
  value: number // -100 (darker) to 100 (brighter)
}

const KEYS = ['rownum', 'rowval', 'colnum', 'colval'] as const
type Key = (typeof KEYS)[number]
const at = (key: Key) => new RegExp(`\\b${key}\\s*=`, 'g')
const list = (key: Key) => new RegExp(`(\\b${key}\\s*=\\s*)\\[([^\\]]*)\\]`)

function ints(text: string): number[] | null {
  const parts = text.split(',').map((x) => x.trim())
  if (parts.length === 1 && parts[0] === '') return []
  if (!parts.every((x) => /^-?\d+$/.test(x))) return null
  return parts.map(Number)
}

// The lines, or null unless each list is given once, as a list of whole numbers, with a value per line
// (anything else is left to the script).
export function readRekt(script: string): RektLine[] | null {
  if (!/\brektlvls\s*\(/.test(script)) return null
  const got = {} as Record<Key, number[]>
  for (const key of KEYS) {
    if ((script.match(at(key)) ?? []).length !== 1) return null
    const m = script.match(list(key))
    const values = m && ints(m[2])
    if (!values) return null
    got[key] = values
  }
  if (got.rownum.length !== got.rowval.length || got.colnum.length !== got.colval.length) return null
  const from = (n: number, near: RektSide, far: RektSide) =>
    n < 0 ? { side: far, line: -n } : { side: near, line: n + 1 }
  return [
    ...got.rownum.map((n, i) => ({ ...from(n, 'top', 'bottom'), value: got.rowval[i] })),
    ...got.colnum.map((n, i) => ({ ...from(n, 'left', 'right'), value: got.colval[i] })),
  ]
}

const clampLine = (n: number) => Math.max(1, Math.round(n) || 1)
const clampValue = (n: number) => Math.min(100, Math.max(-100, Math.round(n) || 0))

// The lines with these lines written in (unchanged if the script isn't one readRekt reads).
export function writeRekt(script: string, lines: RektLine[]): string {
  if (!readRekt(script)) return script
  const index = (l: RektLine) => (l.side === 'top' || l.side === 'left' ? clampLine(l.line) - 1 : -clampLine(l.line))
  const rows = lines.filter((l) => l.side === 'top' || l.side === 'bottom')
  const cols = lines.filter((l) => l.side === 'left' || l.side === 'right')
  const out: Record<Key, number[]> = {
    rownum: rows.map(index),
    rowval: rows.map((l) => clampValue(l.value)),
    colnum: cols.map(index),
    colval: cols.map((l) => clampValue(l.value)),
  }
  return KEYS.reduce((s, key) => s.replace(list(key), `$1[${out[key].join(', ')}]`), script)
}

// Short readout of the lines changed: 'T1+8 R1-4', or 'none' when every value is 0.
export function rektLabel(lines: RektLine[]): string {
  const set = lines
    .filter((l) => l.value)
    .map((l) => `${l.side[0].toUpperCase()}${l.line}${l.value > 0 ? '+' : ''}${l.value}`)
  return set.length ? set.join(' ') : 'none'
}
