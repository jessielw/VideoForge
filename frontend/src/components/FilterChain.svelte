<script lang="ts">
  // A job's (or template's) filter chain: the steps in order, each switched on or off, moved, removed, or
  // its lines edited (an edge filter's side widths in boxes too); Add filter offers the built-in filters
  // by category, a click puts one in its place.
  // The crop and resize steps are only moved here: their values are set in their own sections.
  import { app } from '../lib/state.svelte'
  import { addFilter, moveStep } from '../lib/filterChain'
  import { EDGE_SIDES, readSides, sidesLabel, writeSide, type EdgeSide } from '../lib/edgeSides'
  import { FILTER_CATEGORIES, type Crop, type FilterPreset, type FilterStep, type Resize } from '../lib/types'
  import ChevronDownIcon from '@lucide/svelte/icons/chevron-down'
  import ChevronRightIcon from '@lucide/svelte/icons/chevron-right'
  import ChevronUpIcon from '@lucide/svelte/icons/chevron-up'
  import PlusIcon from '@lucide/svelte/icons/plus'
  import XIcon from '@lucide/svelte/icons/x'
  import { Button } from '$lib/components/ui/button'
  import { Checkbox } from '$lib/components/ui/checkbox'
  import { Input } from '$lib/components/ui/input'
  import * as Popover from '$lib/components/ui/popover'
  import { Textarea } from '$lib/components/ui/textarea'
  import Tip from './Tip.svelte'

  let {
    filters = $bindable(),
    crop,
    resize,
    template = false,
    disabled = false,
    onchange = () => {},
  }: {
    filters: FilterStep[]
    crop?: Crop // shown on the crop step (a template's crop may be per job: none)
    resize: Resize | null
    template?: boolean // a keep-AR resize's height is each job's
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

  function add(p: FilterPreset) {
    const [chain, at] = addFilter(filters, p, app.filterPresets)
    set(chain)
    expanded = p.fill_in ? at : null // opens to type its values in
    open = false
  }

  function summary(s: FilterStep): string {
    if (s.category === 'crop') {
      if (!crop) return 'per job'
      const { left, top, right, bottom } = crop
      return left || top || right || bottom ? `${left}/${top}/${right}/${bottom}` : 'none'
    }
    if (s.category === 'resize')
      return resize ? `${resize.width}×${resize.keep_ar && template ? 'auto' : resize.height}` : 'off'
    const sides = readSides(s.script)
    if (sides) return sidesLabel(sides)
    return FILTER_CATEGORIES.find((c) => c.id === s.category)?.label ?? s.category
  }

  function setSide(i: number, side: EdgeSide, width: number) {
    set(filters.map((x, j) => (j === i ? { ...x, script: writeSide(x.script, side, width) } : x)))
  }
</script>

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

  <ol class="divide-y rounded-lg border text-sm" class:opacity-50={disabled}>
    {#each filters as s, i (i)}
      {@const fixed = s.category === 'crop' || s.category === 'resize'}
      <li class="step" class:open={expanded === i}>
        <div class="flex items-center gap-1 py-1 pr-1 pl-2">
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
            text={fixed ? `Set in the ${s.name} section` : expanded === i ? 'Hide its settings' : 'Show its settings'}
          >
            <button
              class="flex min-w-0 flex-1 items-center gap-x-1 text-left disabled:cursor-default"
              disabled={fixed}
              aria-expanded={fixed ? undefined : expanded === i}
              onclick={() => (expanded = expanded === i ? null : i)}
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
          <span class="step-tools flex shrink-0 items-center gap-1">
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label="Move {s.name} up"
              disabled={disabled || i === 0}
              onclick={() => set(moveStep(filters, i, -1))}
            >
              <ChevronUpIcon />
            </Button>
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label="Move {s.name} down"
              disabled={disabled || i === filters.length - 1}
              onclick={() => set(moveStep(filters, i, 1))}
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
                  expanded = null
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
  .step-tools {
    transition: opacity 120ms;
  }
  @media (hover: hover) and (pointer: fine) {
    .step:not(:hover, :focus-within, .open) .step-tools {
      opacity: 0;
    }
  }
</style>
