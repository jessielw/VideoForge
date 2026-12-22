<script lang="ts">
  // A job's (or template's) filter chain: the steps in order, each switched on or off, moved, removed, or
  // its lines edited (an edge filter's side widths in boxes too); Add filter offers the built-in filters
  // by category, a click puts one in its place.
  // The crop and resize steps are only moved here: their values are set in their own sections, which a
  // click on the step goes to (the page marks them data-filter-section="crop" / "resize").
  // A step moves with its arrows, or by dragging its grip to a gap between the others.
  import { app } from '../lib/state.svelte'
  import { addFilter } from '../lib/filterChain'
  import { EDGE_SIDES, readSides, sidesLabel, writeSide, type EdgeSide } from '../lib/edgeSides'
  import { follow, landing, moveTo } from '../lib/reorder'
  import { REKT_SIDES, readRekt, rektLabel, writeRekt, type RektLine } from '../lib/rektLines'
  import { FILTER_CATEGORIES, type Crop, type FilterPreset, type FilterStep, type Resize } from '../lib/types'
  import ChevronDownIcon from '@lucide/svelte/icons/chevron-down'
  import ChevronRightIcon from '@lucide/svelte/icons/chevron-right'
  import ChevronUpIcon from '@lucide/svelte/icons/chevron-up'
  import GripVerticalIcon from '@lucide/svelte/icons/grip-vertical'
  import PlusIcon from '@lucide/svelte/icons/plus'
  import XIcon from '@lucide/svelte/icons/x'
  import { Button } from '$lib/components/ui/button'
  import { Checkbox } from '$lib/components/ui/checkbox'
  import { Input } from '$lib/components/ui/input'
  import { NativeSelect } from '$lib/components/ui/native-select'
  import * as Popover from '$lib/components/ui/popover'
  import { Textarea } from '$lib/components/ui/textarea'
  import Tip from './Tip.svelte'

  let {
    filters = $bindable(),
    crop,
    resize,
    template = false,
    batch = false,
    disabled = false,
    onchange = () => {},
  }: {
    filters: FilterStep[]
    crop?: Crop // shown on the crop step (a template's crop may be per job: none)
    resize: Resize | null
    template?: boolean // a keep-AR resize's height is each job's
    batch?: boolean // several jobs' chain: the crop and resize are each job's, with no section here to go to
    disabled?: boolean
    onchange?: () => void
  } = $props()

  const uid = $props.id()
  let open = $state(false)
  let expanded = $state<number | null>(null)

  // The add menu: per category (chain order), its filters, each family's strengths side by side.
  const groups = $derived(
    FILTER_CATEGORIES.map((c) => {
      const families = new Map<string, FilterPreset[]>()
      for (const p of app.filterPresets.filter((p) => p.category === c.id))
        families.set(p.family, [...(families.get(p.family) ?? []), p])
      return { ...c, families: [...families.entries()] }
    }).filter((g) => g.families.length),
  )
  const inChain = $derived(new Set(filters.map((s) => s.name)))

  function set(chain: FilterStep[]) {
    filters = chain
    onchange()
  }

  // The step at `from` to the gap `gap` (0 above the first step); the open step stays open as it moves.
  function move(from: number, gap: number) {
    const to = landing(from, gap)
    if (to === from) return
    if (expanded !== null) expanded = follow(expanded, from, to)
    set(moveTo(filters, from, gap))
  }

  // A drag: the step held by its grip, and the gap the pointer is over (where the drop line shows).
  let list = $state<HTMLOListElement>()
  let drag = $state<{ from: number; gap: number } | null>(null)

  function gapAt(y: number): number {
    const rows = [...list!.children] as HTMLElement[]
    const below = rows.findIndex((r) => {
      const b = r.getBoundingClientRect()
      return y < b.top + b.height / 2
    })
    return below < 0 ? rows.length : below
  }

  function grab(e: PointerEvent, i: number) {
    if (disabled || e.button !== 0) return
    e.preventDefault()
    ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
    drag = { from: i, gap: i }
  }
  function dragMove(e: PointerEvent) {
    if (drag) drag.gap = gapAt(e.clientY)
  }
  function drop() {
    if (drag) move(drag.from, drag.gap)
    drag = null
  }

  // Crop or Resize: to its section on this page, its first box focused and the section lit for a moment.
  function goTo(step: string, from: HTMLElement) {
    let target: HTMLElement | null = null
    for (let el = from.parentElement; el && !target; el = el.parentElement)
      target = el.querySelector<HTMLElement>(`[data-filter-section="${step}"]`)
    if (!target) return
    target.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
    target.querySelector<HTMLElement>('input:not([disabled]), button:not([disabled])')?.focus({ preventScroll: true })
    target.animate([{ boxShadow: '0 0 0 2px var(--color-primary)' }, { boxShadow: '0 0 0 2px transparent' }], {
      duration: 1200,
      easing: 'ease-out',
    })
  }

  function add(p: FilterPreset) {
    const [chain, at] = addFilter(filters, p, app.filterPresets)
    set(chain)
    expanded = p.fill_in ? at : null // opens to type its values in
    open = false
  }

  function summary(s: FilterStep): string {
    if (batch && (s.category === 'crop' || s.category === 'resize')) return 'per job'
    if (s.category === 'crop') {
      if (!crop) return 'per job'
      const { left, top, right, bottom } = crop
      return left || top || right || bottom ? `${left}/${top}/${right}/${bottom}` : 'none'
    }
    if (s.category === 'resize')
      return resize ? `${resize.width}×${resize.keep_ar && template ? 'auto' : resize.height}` : 'off'
    const sides = readSides(s.script)
    if (sides) return sidesLabel(sides)
    const rekt = readRekt(s.script)
    if (rekt) return rektLabel(rekt)
    return FILTER_CATEGORIES.find((c) => c.id === s.category)?.label ?? s.category
  }

  function setSide(i: number, side: EdgeSide, width: number) {
    set(filters.map((x, j) => (j === i ? { ...x, script: writeSide(x.script, side, width) } : x)))
  }

  // rektlvls' lines: one changed, one added (the next line in from the last one's side), one removed.
  function setRekt(i: number, lines: RektLine[]) {
    set(filters.map((x, j) => (j === i ? { ...x, script: writeRekt(x.script, lines) } : x)))
  }
  function addRekt(i: number, lines: RektLine[]) {
    const side = lines.at(-1)?.side ?? 'top'
    const line = Math.max(0, ...lines.filter((l) => l.side === side).map((l) => l.line)) + 1
    setRekt(i, [...lines, { side, line, value: 0 }])
  }
</script>

<svelte:window onkeydown={(e) => drag && e.key === 'Escape' && (drag = null)} />

<section class="space-y-2">
  <div class="flex items-center justify-between">
    <span class="section-label">Filters</span>
    <Popover.Root bind:open>
      <Tip
        text="Adds a built-in filter after the other filters in its category. If the chain already has the same filter at another strength, the new one takes its place."
      >
        <Popover.Trigger {disabled}>
          {#snippet child({ props })}
            <Button {...props} variant="outline" size="sm"><PlusIcon />Add filter</Button>
          {/snippet}
        </Popover.Trigger>
      </Tip>
      <!-- To the side, two columns: the whole menu fits without scrolling on most screens. -->
      <Popover.Content
        side="left"
        align="start"
        class="block max-h-(--bits-floating-available-height) w-[44rem] max-w-[90vw] columns-2 gap-6 overflow-auto p-3"
        onEscapeKeydown={(e) => e.stopPropagation()}
      >
        {#each groups as g (g.id)}
          <div class="mb-3 break-inside-avoid space-y-1">
            <Tip class="section-label block" text={g.title}>{g.label}</Tip>
            {#each g.families as [family, presets] (family)}
              <!-- Every row alike: the filter, then a button per variant (Add when it has none). -->
              <Tip class="flex items-center gap-1" side="left" text={presets[0].description}>
                <span class="w-36 shrink-0 truncate text-sm">{family}</span>
                {#each presets as p (p.name)}
                  <Button size="xs" variant={inChain.has(p.name) ? 'default' : 'outline'} onclick={() => add(p)}
                    >{p.variant || 'Add'}</Button
                  >
                {/each}
              </Tip>
            {/each}
          </div>
        {/each}
        {#if !groups.length}<p class="text-sm text-muted-foreground">
            No built-in filters (the server didn't send them).
          </p>{/if}
      </Popover.Content>
    </Popover.Root>
  </div>

  <ol bind:this={list} class="divide-y rounded-lg border text-sm" class:opacity-50={disabled}>
    {#each filters as s, i (i)}
      {@const fixed = s.category === 'crop' || s.category === 'resize'}
      <!-- The drop line: above this step, or below the last; none in the gaps either side of the one held. -->
      {@const line =
        drag && landing(drag.from, drag.gap) !== drag.from
          ? drag.gap === i
            ? 'shadow-[inset_0_2px_0_var(--color-primary)]'
            : drag.gap === filters.length && i === filters.length - 1
              ? 'shadow-[inset_0_-2px_0_var(--color-primary)]'
              : ''
          : ''}
      <li class="step {line}" class:open={expanded === i} class:opacity-50={drag?.from === i} data-step={s.name}>
        <div class="flex items-center gap-1 py-1 pr-1 pl-0.5">
          <Tip class="filter-step-tools flex shrink-0" text="Drag to move (or use the arrows)">
            <span
              class="flex h-6 w-4 touch-none items-center justify-center text-muted-foreground {disabled
                ? 'cursor-default'
                : drag
                  ? 'cursor-grabbing'
                  : 'cursor-grab'}"
              aria-hidden="true"
              data-grip
              onpointerdown={(e) => grab(e, i)}
              onpointermove={dragMove}
              onpointerup={drop}
              onpointercancel={() => (drag = null)}
            >
              <GripVerticalIcon class="size-3.5" />
            </span>
          </Tip>
          {#if fixed}
            <span class="size-4 shrink-0"></span>
          {:else}
            <Checkbox
              checked={s.enabled}
              {disabled}
              aria-label="Use {s.name}"
              onCheckedChange={(on) => set(filters.map((x, j) => (j === i ? { ...x, enabled: !!on } : x)))}
            />
          {/if}
          <Tip
            class="flex min-w-0 flex-1"
            text={fixed && batch
              ? `${s.name}: each job keeps its own`
              : fixed
                ? `Go to the ${s.name} section`
                : expanded === i
                  ? 'Hide its settings'
                  : 'Show its settings'}
          >
            <button
              class="flex min-w-0 flex-1 flex-wrap items-center gap-x-1 text-left"
              disabled={fixed && batch}
              aria-expanded={fixed ? undefined : expanded === i}
              onclick={(e) => (fixed ? goTo(s.category, e.currentTarget) : (expanded = expanded === i ? null : i))}
            >
              {#if fixed}
                <span class="size-3.5 shrink-0"></span>
              {:else}
                <ChevronRightIcon
                  class="size-3.5 shrink-0 text-muted-foreground transition-transform {expanded === i
                    ? 'rotate-90'
                    : ''}"
                />
              {/if}
              <span
                class="truncate {fixed ? 'font-medium' : ''} {s.enabled ? '' : 'text-muted-foreground line-through'}"
                >{s.name}</span
              >
              <span class="readout ml-auto shrink-0 text-xs text-muted-foreground">{summary(s)}</span>
            </button>
          </Tip>
          <!-- Move and remove: shown on the hovered, focused or open row (a touch screen always shows them). -->
          <span class="filter-step-tools flex shrink-0 items-center gap-1">
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label="Move {s.name} up"
              disabled={disabled || i === 0}
              onclick={() => move(i, i - 1)}
            >
              <ChevronUpIcon />
            </Button>
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label="Move {s.name} down"
              disabled={disabled || i === filters.length - 1}
              onclick={() => move(i, i + 2)}
            >
              <ChevronDownIcon />
            </Button>
            {#if fixed}
              <span class="size-6 shrink-0"></span>
            {:else}
              <Button
                variant="ghost"
                size="icon-xs"
                class="hover:text-destructive"
                aria-label="Remove {s.name}"
                {disabled}
                onclick={() => {
                  if (expanded === i) expanded = null
                  else if (expanded !== null && expanded > i) expanded--
                  set(filters.filter((_, j) => j !== i))
                }}
              >
                <XIcon />
              </Button>
            {/if}
          </span>
        </div>
        {#if expanded === i && !fixed}
          {@const sides = readSides(s.script)}
          {@const rekt = sides ? null : readRekt(s.script)}
          <div class="space-y-2 px-2 pb-2">
            {#if sides}
              <!-- The edge widths in boxes, written into the lines below (which stay editable). -->
              <div class="grid grid-cols-[auto_minmax(0,1fr)_auto_minmax(0,1fr)] items-center gap-x-2 gap-y-1">
                {#each EDGE_SIDES as side (side)}
                  <label class="text-xs text-muted-foreground capitalize" for="{uid}-{i}-{side}">{side}</label>
                  <Input
                    id="{uid}-{i}-{side}"
                    class="h-7 w-full text-xs"
                    type="number"
                    min="0"
                    value={sides[side]}
                    {disabled}
                    onchange={(e) => setSide(i, side, +(e.target as HTMLInputElement).value)}
                  />
                {/each}
              </div>
            {/if}
            {#if rekt}
              <!-- rektlvls' rows and columns in boxes, written into the lines below (which stay editable). -->
              <div class="space-y-1" role="group" aria-label="{s.name} lines to adjust">
                {#if rekt.length}
                  <div class="grid grid-cols-[minmax(0,1fr)_4rem_5rem_auto] items-center gap-x-2 gap-y-1">
                    <span class="text-xs text-muted-foreground">Side</span>
                    <span class="text-xs text-muted-foreground">Line</span>
                    <span class="text-xs text-muted-foreground">Adjust</span>
                    <span></span>
                    {#each rekt as l, k (k)}
                      {@const edit = (to: Partial<RektLine>) =>
                        setRekt(
                          i,
                          rekt.map((x, n) => (n === k ? { ...x, ...to } : x)),
                        )}
                      <NativeSelect
                        class="h-7 text-xs capitalize"
                        aria-label="Line {k + 1} side"
                        value={l.side}
                        {disabled}
                        onchange={(e) => edit({ side: e.currentTarget.value as RektLine['side'] })}
                      >
                        {#each REKT_SIDES as side (side)}<option value={side}>{side}</option>{/each}
                      </NativeSelect>
                      <Input
                        class="h-7 w-full text-xs"
                        type="number"
                        min="1"
                        aria-label="Line {k + 1} from the {l.side} edge"
                        value={l.line}
                        {disabled}
                        onchange={(e) => edit({ line: +(e.target as HTMLInputElement).value })}
                      />
                      <Input
                        class="h-7 w-full text-xs"
                        type="number"
                        min="-100"
                        max="100"
                        aria-label="Line {k + 1} adjust"
                        value={l.value}
                        {disabled}
                        onchange={(e) => edit({ value: +(e.target as HTMLInputElement).value })}
                      />
                      <Button
                        variant="ghost"
                        size="icon-xs"
                        class="hover:text-destructive"
                        aria-label="Remove line {k + 1}"
                        {disabled}
                        onclick={() =>
                          setRekt(
                            i,
                            rekt.filter((_, n) => n !== k),
                          )}
                      >
                        <XIcon />
                      </Button>
                    {/each}
                  </div>
                {/if}
                <div class="flex items-center justify-between gap-2">
                  <span class="text-xs text-muted-foreground">
                    Line 1 is the edge. Adjust: −100 darker to 100 brighter
                  </span>
                  <Button variant="outline" size="xs" {disabled} onclick={() => addRekt(i, rekt)}>
                    <PlusIcon /> Line
                  </Button>
                </div>
              </div>
            {/if}
            <Textarea
              class="h-24 w-full font-mono text-xs"
              aria-label="{s.name} lines"
              placeholder="clip = core.std.Levels(clip, ...)"
              bind:value={s.script}
              {disabled}
              onchange={() => onchange()}
            />
          </div>
        {/if}
      </li>
    {/each}
  </ol>
</section>

<style>
  /* With a mouse, a row is its name and readout until it's pointed at or tabbed into. */
  :global(.filter-step-tools) {
    transition: opacity 120ms;
  }
  @media (hover: hover) and (pointer: fine) {
    .step:not(:hover, :focus-within, .open) :global(.filter-step-tools) {
      opacity: 0;
    }
  }
</style>
