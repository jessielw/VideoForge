<script lang="ts">
  // The crop stage's four edges at once (FramePreview's Edges view), laid out like the frame: a strip along the
  // top and the bottom, the left and right edges between them, all as thick (T) and at the preview's zoom. In the
  // middle, the whole frame (fit) with a box where each panel looks; a press or drag there points the top and
  // bottom panels at its column and the left and right at its row. Each panel holds the frame's edge PAD in from
  // its outer side, so it's mostly picture and the line moves over it as that side changes; a crop too deep for
  // that holds the line 40% in and slides the picture under it instead. A drag elsewhere in a panel moves
  // along the edge (panels start at the edge's middle). Each panel edits its own side: the wheel moves it 2 px a
  // notch (the main view's directions), a drag on the line moves it (the picture holds still until it's let go).
  // Ctrl+wheel zooms all four, Shift+wheel moves along the edge. The keys go to the preview's handler (onkey).
  // The same frame image is in all four, laid out with the main view's arithmetic: whole device pixels, the
  // anamorphic shape (ax) across, the margins tinted and a one-pixel line just outside the kept picture.
  // Each panel's chip, in the edge's outer corner, shows its crop with − / + (2 px) and × (back to 0). The lines
  // are red as in the main view, the one a press would grab in the theme colour; the map's boxes are white, the
  // one of the panel under the pointer picked out, and the map dims the cropped-off margins. A press never selects
  // or drags the picture out (the browser's own drag), and a how-to line sits under the map.
  import type { Crop } from '../lib/types'

  type Side = keyof Crop

  let {
    src,
    raw,
    frame,
    W,
    H,
    ax,
    scale,
    dpr,
    crop,
    background,
    editable,
    setSide,
    oncommit,
    onzoom,
    onkey,
  }: {
    src: string // the frame as shown (boosted, with Boost on)
    raw: string // the frame as rendered, for the edge readout
    frame: number
    W: number // the frame's size, px
    H: number
    ax: number // drawn ax times as wide as its rows' scale (an anamorphic frame at its shape)
    scale: number // screen (device) pixels per frame pixel, down
    dpr: number
    crop: Crop
    background: string // the matte
    editable: boolean // the wheel and the lines edit the crop
    setSide: (side: Side, v: number, live?: boolean) => void // even, clamped (FramePreview's); live: a draft
    oncommit: () => void // a dragged line let go: the draft is saved
    onzoom: (dir: number) => void
    onkey: (e: KeyboardEvent) => void
  } = $props()

  const SIDES: Side[] = ['top', 'left', 'right', 'bottom']
  const CORNERS: Record<Side, string> = {
    top: 'top-1.5 left-1.5',
    left: 'top-1.5 left-1.5',
    right: 'top-1.5 right-1.5',
    bottom: 'bottom-1.5 left-1.5',
  }
  const CHIP_BUTTON =
    'min-w-6 cursor-pointer border-l border-white/20 px-1.5 hover:bg-white/20 focus-visible:bg-white/20 focus-visible:outline-none disabled:cursor-default disabled:opacity-40 disabled:hover:bg-transparent'
  const AREAS: Record<Side, string> = {
    top: '1 / 1 / 2 / 4',
    left: '2 / 1 / 3 / 2',
    right: '2 / 3 / 3 / 4',
    bottom: '3 / 1 / 4 / 4',
  }
  const NAMES: Record<Side, string> = { top: 'Top', left: 'Left', right: 'Right', bottom: 'Bottom' }
  const PAD = 24 // matte past the frame's ends, px
  const HIT = 6 // how close to the line (screen px) a press grabs it
  const across = (side: Side) => side === 'top' || side === 'bottom' // the panel runs across the frame

  const css = $derived(scale / dpr) // CSS px per frame pixel, down
  const cssX = $derived(css * ax) // and across
  const snap = (v: number) => Math.round(v * scale) / dpr
  const snapX = (v: number) => Math.round(v * scale * ax) / dpr
  const dev = (v: number) => Math.round(v * dpr) / dpr // on a whole device pixel
  const dispW = $derived(Math.floor(W * scale * ax) / dpr)
  const dispH = $derived(Math.floor(H * scale) / dpr)

  // The view's size, for the panels' thickness: about a third of its short side.
  let rw = $state(0)
  let rh = $state(0)
  const T = $derived(Math.max(72, Math.round(Math.min(rw, rh) * 0.3)))
  let mid = $state({ w: 0, h: 0 }) // the middle's size, for the map
  let hintH = $state(0) // the how-to line under the map
  const mapK = $derived(Math.min((mid.w - 16) / (W * ax), (mid.h - 24 - hintH) / H)) // CSS px per frame px, down
  const mapW = $derived(Math.max(0, W * ax * mapK))
  const mapH = $derived(Math.max(0, H * mapK))

  let size = $state<Record<Side, { w: number; h: number }>>({
    top: { w: 0, h: 0 },
    left: { w: 0, h: 0 },
    right: { w: 0, h: 0 },
    bottom: { w: 0, h: 0 },
  })
  // Where each panel looks along its edge: the frame pixel at its middle (null: the edge's middle).
  let along = $state<Record<Side, number | null>>({ top: null, left: null, right: null, bottom: null })
  // --- the edge readout: how bright the first kept rows (columns) are, from the crop line in ---
  // Each value is the mean luma (Rec. 709 weights, 0..255 as in the 8-bit preview PNG) of one row or column,
  // over the kept span only, so bars on the other sides don't pull it down. A value is flagged when it's off
  // the steady level (the median of the next REF lines) by more than max(3, 10%): a dim or bright border line.
  const READ = 5
  const REF = 10
  let pixels = $state.raw<ImageData | null>(null) // the frame's pixels: the last one's until the new one is read
  $effect(() => {
    const url = raw
    let live = true
    const img = new Image()
    img.onload = () => {
      if (!live || !img.naturalWidth) return
      const canvas = document.createElement('canvas')
      canvas.width = img.naturalWidth
      canvas.height = img.naturalHeight
      const ctx = canvas.getContext('2d', { willReadFrequently: true })!
      ctx.drawImage(img, 0, 0)
      pixels = ctx.getImageData(0, 0, canvas.width, canvas.height)
    }
    img.src = url
    return () => {
      live = false
    }
  })

  // The mean luma of the i-th kept line in from a side's crop line (null past the kept picture).
  function lineLuma(px: ImageData, c: Crop, side: Side, i: number): number | null {
    const { width: w, height: h, data } = px
    const x0 = c.left,
      x1 = w - c.right,
      y0 = c.top,
      y1 = h - c.bottom
    if (x1 <= x0 || y1 <= y0) return null
    const row = side === 'top' ? y0 + i : side === 'bottom' ? y1 - 1 - i : -1
    const col = side === 'left' ? x0 + i : side === 'right' ? x1 - 1 - i : -1
    if (row >= 0 ? row < y0 || row >= y1 : col < x0 || col >= x1) return null
    let sum = 0
    let n = 0
    if (row >= 0)
      for (let x = x0, k = (row * w + x0) * 4; x < x1; x++, k += 4, n++)
        sum += 0.2126 * data[k] + 0.7152 * data[k + 1] + 0.0722 * data[k + 2]
    else
      for (let y = y0, k = (y0 * w + col) * 4; y < y1; y++, k += w * 4, n++)
        sum += 0.2126 * data[k] + 0.7152 * data[k + 1] + 0.0722 * data[k + 2]
    return sum / n
  }

  function readout(px: ImageData, c: Crop, side: Side) {
    const lines: number[] = []
    for (let i = 0; i < READ + REF; i++) {
      const v = lineLuma(px, c, side, i)
      if (v === null) break
      lines.push(v)
    }
    const rest = lines.slice(READ).sort((a, b) => a - b)
    const ref = rest.length ? rest[Math.floor(rest.length / 2)] : null
    return lines.slice(0, READ).map((v) => ({
      v: Math.round(v),
      off: ref !== null && Math.abs(v - ref) > Math.max(3, ref * 0.1),
    }))
  }

  // Each side's readout at the crop shown (a dragged line's draft too), in the PNG's pixels (the frame's).
  const reads = $derived.by(() => {
    const px = pixels
    if (!px) return null
    return Object.fromEntries(SIDES.map((s) => [s, readout(px, crop, s)])) as Record<
      Side,
      { v: number; off: boolean }[]
    >
  })

  let hover = $state<Side | null>(null) // the panel under the pointer: its box on the map stands out
  let near = $state<Side | null>(null) // the pointer is on this panel's line, so a press drags it
  // A line being dragged: the picture holds where it was (cross) until it's let go.
  let held = $state<{ side: Side; id: number; from: number; at: number; cross: number } | null>(null)
  let pan = $state<{ side: Side; id: number; from: number; at: number } | null>(null)
  let wheelRest = 0 // touchpads scroll in small steps; they add up to a notch

  // The line's place in the frame, CSS px from its left (or top) edge, down (or across) the panel.
  function linePos(side: Side) {
    if (side === 'top') return snap(crop.top)
    if (side === 'bottom') return dispH - snap(crop.bottom)
    if (side === 'left') return snapX(crop.left)
    return dispW - snapX(crop.right)
  }

  // The range along the edge a panel's middle can show: the frame's ends with PAD of matte past them.
  function alongRange(side: Side) {
    const room = across(side) ? size[side].w : size[side].h
    const unit = across(side) ? cssX : css
    const len = across(side) ? W : H
    return { lo: (room / 2 - PAD) / unit, hi: len - (room / 2 - PAD) / unit, mid: len / 2 }
  }

  function alongOf(side: Side) {
    const { lo, hi, mid } = alongRange(side)
    return lo > hi ? mid : Math.max(lo, Math.min(hi, along[side] ?? mid))
  }

  // The cropped-off margin on a side, CSS px.
  function margin(side: Side) {
    return across(side) ? snap(crop[side]) : snapX(crop[side])
  }

  // The frame's place in a panel: its edge PAD in from the panel's outer side (the line no deeper than 40% in),
  // and at the panel's place along the edge.
  function place(side: Side) {
    const { w, h } = size[side]
    const room = across(side) ? w : h
    const unit = across(side) ? cssX : css
    const off = dev(room / 2 - alongOf(side) * unit)
    const thick = across(side) ? h : w
    const line = Math.min(PAD + margin(side), thick * 0.4) // the line's distance from the outer side
    const outer = side === 'top' || side === 'left'
    const cross = held?.side === side ? held.cross : dev(outer ? line - linePos(side) : thick - line - linePos(side))
    return across(side) ? { x: off, y: cross } : { x: cross, y: off }
  }

  // The pointer's distance from the panel's line, screen px.
  function fromLine(side: Side, e: MouseEvent, panel: HTMLElement) {
    const r = panel.getBoundingClientRect()
    const p = place(side)
    return across(side) ? e.clientY - r.top - (p.y + linePos(side)) : e.clientX - r.left - (p.x + linePos(side))
  }

  // Ctrl+wheel anywhere in the view zooms the panels (the page's own zoom stays out of it).
  function onrootwheel(e: WheelEvent) {
    if (!(e.ctrlKey || e.metaKey)) return
    e.preventDefault()
    onzoom(e.deltaY > 0 ? -1 : 1)
  }

  function onwheel(side: Side, e: WheelEvent) {
    if (e.ctrlKey || e.metaKey) return // the view's (onrootwheel)
    e.preventDefault()
    const d0 = (e.deltaY || e.deltaX) * (e.deltaMode === 1 ? 40 : 1)
    if (e.shiftKey || !editable) {
      along[side] = alongOf(side) + d0 / (across(side) ? cssX : css)
      along[side] = alongOf(side)
      return
    }
    let d = d0
    if (Math.abs(d) < 50) {
      wheelRest += d
      if (Math.abs(wheelRest) < 50) return
      d = wheelRest
    }
    wheelRest = 0
    // The top and bottom lines follow the wheel (down moves them down); down crops the left and right in.
    setSide(side, crop[side] + 2 * Math.sign(d) * (side === 'bottom' ? -1 : 1))
  }

  let root = $state<HTMLDivElement>()

  // A press neither selects nor starts the browser's drag of a picture; it still focuses the view, for the keys.
  function claim(e: PointerEvent) {
    e.preventDefault()
    root?.focus({ preventScroll: true })
  }

  function onpointerdown(side: Side, e: PointerEvent) {
    if (e.button !== 0) return
    claim(e)
    const panel = e.currentTarget as HTMLElement
    const at = across(side) ? e.clientX : e.clientY
    if (editable && Math.abs(fromLine(side, e, panel)) <= HIT) {
      const p = place(side)
      held = {
        side,
        id: e.pointerId,
        from: crop[side],
        at: across(side) ? e.clientY : e.clientX,
        cross: across(side) ? p.y : p.x,
      }
    } else pan = { side, id: e.pointerId, from: alongOf(side), at }
    panel.setPointerCapture(e.pointerId)
  }

  function onpointermove(side: Side, e: PointerEvent) {
    if (held?.side === side && e.pointerId === held.id) {
      // The line follows the pointer over the held picture: down (or right) moves it down (or right).
      const d = (across(side) ? e.clientY : e.clientX) - held.at
      const px = d / (across(side) ? css : cssX)
      setSide(side, held.from + (side === 'top' || side === 'left' ? px : -px), true)
    } else if (pan?.side === side && e.pointerId === pan.id) {
      const d = (across(side) ? e.clientX : e.clientY) - pan.at
      along[side] = pan.from - d / (across(side) ? cssX : css)
      along[side] = alongOf(side)
    } else if (editable) {
      near = Math.abs(fromLine(side, e, e.currentTarget as HTMLElement)) <= HIT ? side : null
    }
  }

  function onpointerup(e: PointerEvent) {
    if (held && e.pointerId === held.id) {
      held = null
      oncommit()
    }
    if (pan && e.pointerId === pan.id) pan = null
    ;(e.currentTarget as HTMLElement).releasePointerCapture(e.pointerId)
  }

  // What a panel shows, in % of the frame (for its box on the map).
  function seen(side: Side) {
    const p = place(side)
    const { w, h } = size[side]
    const cl = (v: number, n: number) => Math.max(0, Math.min(100, (v / n) * 100))
    const x0 = cl(-p.x / cssX, W)
    const y0 = cl(-p.y / css, H)
    return { x: x0, y: y0, w: cl((w - p.x) / cssX, W) - x0, h: cl((h - p.y) / css, H) - y0 }
  }

  // The map: the top and bottom panels go to the pointer's column, the left and right to its row.
  let aiming = $state(-1)
  function aim(e: PointerEvent) {
    const r = (e.currentTarget as HTMLElement).getBoundingClientRect()
    const x = ((e.clientX - r.left) / r.width) * W
    const y = ((e.clientY - r.top) / r.height) * H
    along = { top: x, bottom: x, left: y, right: y }
    for (const s of SIDES) along[s] = alongOf(s)
  }

  function cursor(side: Side) {
    if (held?.side === side || (!held && near === side)) return across(side) ? 'cursor-ns-resize' : 'cursor-ew-resize'
    return pan?.side === side ? 'cursor-grabbing' : 'cursor-grab'
  }
</script>

<!-- A focusable view: the preview's keys (frames, zoom, save) work here too. -->
<!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
<div
  bind:this={root}
  class="absolute inset-0 grid gap-px border border-border bg-border outline-none select-none focus-visible:border-primary/60"
  style="grid-template-columns:{T}px minmax(0,1fr) {T}px;grid-template-rows:{T}px minmax(0,1fr) {T}px"
  bind:clientWidth={rw}
  bind:clientHeight={rh}
  tabindex="0"
  role="application"
  aria-label="Frame {frame}, the four crop edges: arrow keys step, Ctrl+wheel zooms, {editable
    ? "the wheel moves a panel's crop line, a drag on the line moves it, a drag elsewhere or Shift+wheel moves along the edge"
    : 'a drag moves along the edge'}"
  onkeydown={onkey}
  onwheel={onrootwheel}
  ondragstart={(e) => e.preventDefault()}
  data-edges
>
  {#each SIDES as side (side)}
    {@const p = place(side)}
    {@const t = snap(crop.top)}
    {@const b = snap(crop.bottom)}
    {@const px = 1 / dpr}
    {@const line = (s: Side) =>
      s === side && (held?.side === side || (!held && near === side)) ? 'var(--primary)' : 'var(--destructive)'}
    <div
      class="relative touch-none overflow-hidden {cursor(side)}"
      style:grid-area={AREAS[side]}
      style:background
      bind:clientWidth={size[side].w}
      bind:clientHeight={size[side].h}
      onwheel={(e) => onwheel(side, e)}
      onpointerdown={(e) => onpointerdown(side, e)}
      onpointermove={(e) => onpointermove(side, e)}
      {onpointerup}
      onpointercancel={onpointerup}
      onpointerenter={() => (hover = side)}
      onpointerleave={() => {
        hover = null
        if (!held) near = null
      }}
      data-edge={side}
      role="group"
      aria-label="{NAMES[side]} edge"
    >
      <div class="absolute" style="left:{p.x}px;top:{p.y}px;width:{dispW}px;height:{dispH}px">
        <img
          {src}
          alt="Frame {frame}, {side} edge"
          draggable="false"
          class="block h-full w-full select-none"
          style="image-rendering: {scale >= 1 ? 'pixelated' : 'auto'}"
        />
        <div class="pointer-events-none absolute inset-0">
          <div class="absolute inset-x-0 top-0 bg-destructive/35" style="height:{t}px"></div>
          <div class="absolute inset-x-0 bottom-0 bg-destructive/35" style="height:{b}px"></div>
          <div
            class="absolute left-0 bg-destructive/35"
            style="top:{t}px;bottom:{b}px;width:{snapX(crop.left)}px"
          ></div>
          <div
            class="absolute right-0 bg-destructive/35"
            style="top:{t}px;bottom:{b}px;width:{snapX(crop.right)}px"
          ></div>
          <div
            class="absolute box-border"
            style="left:{snapX(crop.left) - px}px;top:{t - px}px;right:{snapX(crop.right) - px}px;bottom:{b -
              px}px;border:{px}px solid;border-color:{line('top')} {line('right')} {line('bottom')} {line('left')}"
          ></div>
        </div>
      </div>
      <!-- The side's chip, in its outer corner: its crop, a 2 px nudge either way, and back to 0. -->
      <!-- svelte-ignore a11y_no_noninteractive_element_interactions (the press stays off the panel) -->
      <div
        class="absolute {CORNERS[side]} flex max-w-[calc(100%-0.75rem)] flex-col {side === 'right'
          ? 'items-end'
          : 'items-start'} gap-px text-xs whitespace-nowrap text-white"
        onpointerdown={(e) => e.stopPropagation()}
        role="group"
        aria-label="{NAMES[side]} crop"
      >
        <!-- Never wider than the panel: the buttons wrap under the name in a narrow one. -->
        <div class="flex max-w-full flex-wrap items-stretch bg-black/75 shadow">
          <span class="readout px-1.5 py-0.5" data-edge-label={side}>{NAMES[side]} {crop[side]}</span>
          {#if editable}
            <button
              type="button"
              class={CHIP_BUTTON}
              aria-label="Crop 2 px less from the {side}"
              title="Crop 2 px less"
              disabled={crop[side] <= 0}
              onclick={() => setSide(side, crop[side] - 2)}>−</button
            >
            <button
              type="button"
              class={CHIP_BUTTON}
              aria-label="Crop 2 px more from the {side}"
              title="Crop 2 px more"
              onclick={() => setSide(side, crop[side] + 2)}>+</button
            >
            {#if crop[side] > 0}
              <button
                type="button"
                class="{CHIP_BUTTON} hover:bg-destructive focus-visible:bg-destructive"
                aria-label="Reset the {side} crop to 0"
                title="Reset to 0"
                onclick={() => setSide(side, 0)}>×</button
              >
            {/if}
          {/if}
        </div>
        {#if reads && reads[side].length}
          <!-- The first kept lines' brightness, from the crop line in; one off the steady level is flagged. -->
          <!-- The right side's read right to left, so the edge's value sits by the edge. -->
          <span
            class="readout flex max-w-full flex-wrap gap-x-2 bg-black/75 px-1.5 py-0.5 shadow {side === 'right'
              ? 'flex-row-reverse'
              : ''}"
            title="Average brightness (0–255) of the first {READ} kept {across(side)
              ? 'rows'
              : 'columns'}, from the crop line in. Red: off the steady level of the next {REF}, a dirty border line. Limited-range black is about 16."
            data-edge-read={side}
          >
            {#each reads[side] as r, i (i)}<span
                class={r.off ? 'font-semibold text-red-400' : 'text-white/85'}
                data-v
                data-off={r.off || undefined}>{r.v}</span
              >{/each}
          </span>
        {/if}
      </div>
    </div>
  {/each}
  <!-- The middle: the whole frame, a box where each panel looks. -->
  <div
    class="flex flex-col items-center justify-center gap-2 overflow-hidden p-2"
    style="grid-area:2 / 2 / 3 / 3;background:{background}"
    bind:clientWidth={mid.w}
    bind:clientHeight={mid.h}
  >
    {#if mapW > 0 && mapH > 0}
      {@const pct = (v: number, n: number) => (v / n) * 100}
      <div
        class="relative cursor-crosshair touch-none"
        style="width:{mapW}px;height:{mapH}px"
        role="group"
        aria-label="Where the panels look: press or drag to point them"
        onpointerdown={(e) => {
          if (e.button !== 0) return
          claim(e)
          aiming = e.pointerId
          ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
          aim(e)
        }}
        onpointermove={(e) => e.pointerId === aiming && aim(e)}
        onpointerup={() => (aiming = -1)}
        onpointercancel={() => (aiming = -1)}
        data-edge-map
      >
        <img {src} alt="" draggable="false" class="block h-full w-full select-none" />
        <div class="pointer-events-none absolute inset-0">
          <!-- The cropped-off margins, dimmed: what's kept stands out. -->
          <div class="absolute inset-x-0 top-0 bg-black/60" style="height:{pct(crop.top, H)}%"></div>
          <div class="absolute inset-x-0 bottom-0 bg-black/60" style="height:{pct(crop.bottom, H)}%"></div>
          <div
            class="absolute left-0 bg-black/60"
            style="top:{pct(crop.top, H)}%;bottom:{pct(crop.bottom, H)}%;width:{pct(crop.left, W)}%"
          ></div>
          <div
            class="absolute right-0 bg-black/60"
            style="top:{pct(crop.top, H)}%;bottom:{pct(crop.bottom, H)}%;width:{pct(crop.right, W)}%"
          ></div>
          <div
            class="absolute box-border border border-destructive"
            style="left:{pct(crop.left, W)}%;top:{pct(crop.top, H)}%;right:{pct(crop.right, W)}%;bottom:{pct(
              crop.bottom,
              H,
            )}%"
          ></div>
          {#each SIDES as side (side)}
            {@const v = seen(side)}
            <div
              class="absolute box-border shadow-[0_0_0_1px_rgb(0_0_0/0.6)] {hover === side
                ? 'z-10 border-2 border-white bg-white/20'
                : hover
                  ? 'border border-white/40'
                  : 'border border-white/90'}"
              data-hover={hover === side || undefined}
              style="left:{v.x}%;top:{v.y}%;width:{v.w}%;height:{v.h}%"
              data-seen={side}
            ></div>
          {/each}
        </div>
      </div>
    {/if}
    <p
      class="max-w-full shrink-0 bg-black/60 px-2 py-0.5 text-center text-[11px] leading-snug text-white"
      bind:clientHeight={hintH}
    >
      {editable ? 'Wheel or drag a line: crop · ' : ''}Drag: look along · Ctrl+wheel: zoom
    </p>
  </div>
</div>
