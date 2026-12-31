// A keep-AR resize, fitted as core.video.settings fits it (the same integer rounding, so the size shown here
// is the size the server saves): the height follows the width, keeping the display aspect ratio of the
// picture going into the resize (the cropped source; an anamorphic source's pixel aspect included).
import type { Crop, Resize, VideoSettings } from './types'

// The picture going into the resize: its pixels, and a pixel's shape (width / height, sarNum / sarDen).
export interface Geometry {
  width: number
  height: number
  sarNum: number
  sarDen: number
}

export const MODS = [2, 4, 8, 16]
export const KERNELS = ['Spline36', 'Spline64', 'Lanczos', 'Bicubic', 'Bilinear', 'Point']
// StaxRip's width menu: the usual targets, by the height they make of 16:9.
export const WIDTHS = [
  { width: 3840, label: '2160p' },
  { width: 2560, label: '1440p' },
  { width: 1920, label: '1080p' },
  { width: 1280, label: '720p' },
  { width: 1024, label: '576p' },
  { width: 854, label: '480p' },
]

// One extra argument of a resize and the comma after it, as core.video.settings.resize_args reads them.
const ARG =
  /\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(-?(?:(?:0|[1-9][0-9]*)(?:[.][0-9]+)?|[.][0-9]+)|'[^'"\\\r\n]*'|"[^'"\\\r\n]*")\s*(,|$)/y

// A resize's extra arguments by name, or what's wrong with them (the server refuses the same ones).
export function resizeArgs(text = ''): { args: Record<string, string>; error: string } {
  const found = new Map<string, string>()
  const fail = (error: string) => ({ args: {}, error })
  text = text.trim()
  ARG.lastIndex = 0
  for (let at = 0; at < text.length; at = ARG.lastIndex) {
    const m = ARG.exec(text)
    if (!m) return fail('Type name=value pairs with commas between, such as src_top=1, src_height=1606.')
    const [, name, value] = m
    if (['clip', 'width', 'height'].includes(name)) return fail(`${name} is already in the call.`)
    if (found.has(name)) return fail(`${name} is there twice.`)
    if (/^src_(left|top|width|height)$/.test(name) && /^['"]/.test(value)) return fail(`${name} must be a number.`)
    if (/^src_(width|height)$/.test(name) && +value <= 0) return fail(`${name} must be more than 0.`)
    found.set(name, value)
  }
  return { args: Object.fromEntries(found), error: '' }
}

// The part of g the resize reads: its src_width and src_height arguments' size (Resize.window).
export function sampled(r: Resize | null, g: Geometry): Geometry {
  const { args } = resizeArgs(r?.args)
  return { ...g, width: +(args.src_width ?? g.width), height: +(args.src_height ?? g.height) }
}

const floorDiv = (a: number, b: number) => (a - (a % b)) / b // exact for non-negative safe integers

// The nearest multiple of mod (halves up; at least mod), of the fraction num / den.
function roundMod(num: number, den: number, mod: number): number {
  return Math.max(mod, floorDiv(2 * num + den * mod, 2 * den * mod) * mod)
}

export const snap = (value: number, mod: number) => roundMod(Math.max(0, Math.round(value)), 1, mod)

// A size as integers in the same proportion, for the exact rounding: src_height=1606.5 has a fraction.
function whole(g: Geometry): [number, number] {
  const by = Number.isInteger(g.width) && Number.isInteger(g.height) ? 1 : 1000
  return [Math.round(g.width * by), Math.round(g.height * by)]
}

export function fitHeight(width: number, g: Geometry, mod: number): number {
  const [w, h] = whole(g)
  return roundMod(width * h * g.sarDen, w * g.sarNum, mod)
}

export function fitWidth(height: number, g: Geometry, mod: number): number {
  const [w, h] = whole(g)
  return roundMod(height * w * g.sarNum, h * g.sarDen, mod)
}

// The display aspect ratio of the picture going in.
export const displayAspect = (g: Geometry) => (g.width * g.sarNum) / (g.height * g.sarDen)

// How far width x height is from it, in percent.
export const arError = (width: number, height: number, g: Geometry) => (width / height / displayAspect(g) - 1) * 100

// The shape of the encode's pixels (width / height), as VideoSettings.output_sar: the source's without a
// resize, square after a keep-AR one, the shape undoing a fixed size's stretch (square within 1%).
export function outputShape(r: Resize | null, g: Geometry): number {
  const sar = g.sarNum / g.sarDen
  if (!r) return sar
  if (r.keep_ar || r.width <= 0 || r.height <= 0) return 1
  g = sampled(r, g)
  const shape = (sar * g.width * r.height) / (g.height * r.width)
  return Math.abs(shape - 1) <= 0.01 ? 1 : shape
}

// The shape of the preview frame's pixels, so it shows as the encode plays: the output's (the shape the
// encode is told; a custom body's isn't known, so it shows as stored), or the crop view's, which leaves out
// a resize after the crop (its pixels are the source's then).
export function previewShape(video: VideoSettings, source: Geometry | null, stage: 'crop' | 'output'): number {
  if (!source || video.custom !== null) return 1
  const at = (c: string) => video.filters.findIndex((s) => s.category === c)
  if (stage === 'crop' && at('crop') < at('resize')) return source.sarNum / source.sarDen
  return outputShape(video.resize, resizeInput(video, source))
}

// The source's geometry less the crop when the crop step comes before the resize (VideoSettings.resize_input).
export function resizeInput(video: VideoSettings, source: Geometry): Geometry {
  let { width, height } = source
  for (const s of video.filters) {
    if (s.category === 'resize') break
    if (s.category === 'crop') {
      const c: Crop = video.crop
      width -= c.left + c.right
      height -= c.top + c.bottom
    }
  }
  return { ...source, width, height }
}

// A keep-AR resize fitted to g (VideoSettings.fit_resize); others as they are.
export function fitted(r: Resize, g: Geometry | null): Resize {
  if (!r.keep_ar || !g || g.width <= 0 || g.height <= 0) return r
  const width = snap(r.width, r.mod)
  return { ...r, width, height: fitHeight(width, sampled(r, g), r.mod) }
}
