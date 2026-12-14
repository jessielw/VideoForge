// Moving one item of a list to a gap: `gap` counts the gaps from the top (0 above the first item,
// length below the last), as a drag's drop line shows it.

// Where the item lands, as an index of the new list.
export const landing = (from: number, gap: number) => (gap > from ? gap - 1 : gap)

export function moveTo<T>(list: T[], from: number, gap: number): T[] {
  const out = [...list]
  const [item] = out.splice(from, 1)
  out.splice(landing(from, gap), 0, item)
  return out
}

// Where an item at `index` is after the item at `from` moved to `to` (indexes of the new list).
export function follow(index: number, from: number, to: number): number {
  if (index === from) return to
  if (from < index && index <= to) return index - 1
  if (to <= index && index < from) return index + 1
  return index
}
