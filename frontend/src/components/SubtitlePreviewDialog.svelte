<script lang="ts">
  // A subtitle track's cues, to judge whether it's worth extracting and OCRing (a "forced" track that's only
  // the opening credits, say) or what a text track holds. Image tracks (PGS, VobSub) show each cue as drawn,
  // with where it sits on the picture; text tracks (SRT, ASS) their lines, searchable. The timeline shows where
  // in the movie the cues fall; a click scrolls to one. The server reads an MKV track through its index (a few
  // MB of an 80 GB remux) and keeps it, so each image is drawn as it scrolls into view.
  import CheckIcon from '@lucide/svelte/icons/check'
  import FileDownIcon from '@lucide/svelte/icons/file-down'
  import LoaderCircleIcon from '@lucide/svelte/icons/loader-circle'
  import RotateCwIcon from '@lucide/svelte/icons/rotate-cw'
  import SearchIcon from '@lucide/svelte/icons/search'
  import { tick } from 'svelte'
  import { toast } from 'svelte-sonner'
  import { Badge } from '$lib/components/ui/badge'
  import { Button } from '$lib/components/ui/button'
  import * as Dialog from '$lib/components/ui/dialog'
  import { Input } from '$lib/components/ui/input'
  import { Toggle } from '$lib/components/ui/toggle'
  import { api } from '../lib/api'
  import { basename, bytes, duration, languageName, timecode } from '../lib/format'
  import { LatestRequest } from '../lib/latestRequest'
  import type { JobDetail, SubTrack, SubtitleCue, SubtitlePreview } from '../lib/types'
  import Tip from './Tip.svelte'

  let { track = $bindable(null), job }: { track?: SubTrack | null; job: JobDetail } = $props()

  let preview = $state<SubtitlePreview | null>(null)
  let error = $state('')
  let slow = $state(false) // the spinner shows only past a moment: a kept track just appears
  let forcedOnly = $state(false)
  let search = $state('')
  let style = $state<string | null>(null) // an ASS style's lines alone
  let saving = $state(false)
  let savedPaths = $state<string[]>([])
  let forcedPaths = $state<string[]>([]) // the forced captions alone, once saved
  let lit = $state<number | null>(null) // the cue the timeline jumped to, highlighted for a moment
  let list = $state<HTMLElement | null>(null)
  let timer: ReturnType<typeof setTimeout> | undefined
  let litTimer: ReturnType<typeof setTimeout> | undefined
  const latest = new LatestRequest()

  const id = $derived(job.id)
  const key = $derived(track?.key ?? '')
  const label = $derived.by(() => {
    if (!track) return ''
    const where = track.external_path ? basename(track.external_path) : `#${track.id} ${track.format.toUpperCase()}`
    return `${where} · ${languageName(track.language)}${track.title ? ` · ${track.title}` : ''}`
  })

  type Row = SubtitleCue & { n: number }
  const rows = $derived<Row[]>((preview?.cues ?? []).map((c, n) => ({ ...c, n })))
  const needle = $derived(search.trim().toLowerCase())
  // An ASS cue's style is "Signs", or "Default · Kiki" with its actor: the chips go by the style alone
  const styleOf = (c: SubtitleCue) => (c.style ?? '').split(' · ')[0]
  const styles = $derived.by(() => {
    const counts = new Map<string, number>()
    for (const c of preview?.cues ?? []) if (c.style) counts.set(styleOf(c), (counts.get(styleOf(c)) ?? 0) + 1)
    return [...counts].sort((a, b) => b[1] - a[1])
  })
  const shown = $derived(
    rows.filter(
      (c) =>
        (!forcedOnly || c.forced) &&
        (style === null || styleOf(c) === style) &&
        (!needle || (c.text ?? '').toLowerCase().includes(needle) || (c.style ?? '').toLowerCase().includes(needle)),
    ),
  )
  const filtered = $derived(shown.length < rows.length)
  const shownSet = $derived(new Set(shown.map((c) => c.n)))
  const end = (c: SubtitleCue) => c.end_ms ?? c.start_ms
  // The timeline runs the source's length (or to the last cue, past it)
  const length = $derived(Math.max(job.source_facts?.duration_ms ?? 0, ...(preview?.cues ?? []).map((c) => end(c)), 1))
  const span = $derived.by(() => {
    const cues = preview?.cues ?? []
    if (!cues.length) return ''
    return `${duration(cues[0].start_ms / 1000)} – ${duration(end(cues[cues.length - 1]) / 1000)}`
  })
  const noun = $derived(preview?.kind === 'text' ? 'lines' : 'captions')
  // .sup, .idx/.sub, .srt, .ass, .ssa: what Save writes
  const saveLabel = $derived((preview?.save_paths ?? []).map((p) => p.slice(p.lastIndexOf('.'))).join('/'))

  $effect(() => {
    if (key) load(id, key)
    else {
      latest.invalidate()
      clearTimeout(timer)
    }
  })

  async function load(id: string, key: string) {
    preview = null
    error = search = ''
    savedPaths = forcedPaths = []
    forcedOnly = false
    style = null
    slow = false
    lit = null
    clearTimeout(timer)
    timer = setTimeout(() => (slow = true), 150)
    const result = await latest.run(() => api.subtitlePreview(id, key))
    if (!result) return // a newer request (or closing) took over
    clearTimeout(timer)
    slow = false
    if ('error' in result) error = result.error
    else {
      preview = result.value
      if (preview.saved) savedPaths = preview.save_paths
      if (preview.forced_saved) forcedPaths = preview.forced_save_paths
    }
  }

  async function save(forced = false) {
    saving = true
    try {
      const r = await api.saveSubtitles(id, key, forced)
      if (forced) forcedPaths = r.paths
      else savedPaths = r.paths
      const names = r.paths.map(basename).join(' and ')
      toast.success(r.written ? `Saved ${names}` : `${names} ${r.paths.length > 1 ? 'are' : 'is'} already there`)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    } finally {
      saving = false
    }
  }

  // The timeline: a click scrolls to the cue nearest that time (clearing a filter that hides it)
  async function jump(e: MouseEvent) {
    const bar = e.currentTarget as HTMLElement
    const at = ((e.clientX - bar.getBoundingClientRect().left) / bar.clientWidth) * length
    if (!rows.length) return
    let best = rows[0]
    for (const c of rows) if (Math.abs(c.start_ms - at) < Math.abs(best.start_ms - at)) best = c
    if (!shown.includes(best)) {
      forcedOnly = false
      search = ''
      style = null
    }
    await tick()
    list?.querySelector(`[data-cue="${best.n}"]`)?.scrollIntoView({ block: 'center', behavior: 'smooth' })
    lit = best.n
    clearTimeout(litTimer)
    litTimer = setTimeout(() => (lit = null), 1500)
  }

  const times = (c: SubtitleCue) =>
    c.end_ms === null ? timecode(c.start_ms / 1000) : `${timecode(c.start_ms / 1000)} → ${timecode(c.end_ms / 1000)}`
  const pct = (ms: number) => `${Math.min(100, (ms / length) * 100)}%`
</script>

<Dialog.Root open={!!track} onOpenChange={(o) => !o && (track = null)}>
  <Dialog.Content class="flex max-h-[90vh] flex-col sm:max-w-5xl">
    <Dialog.Header>
      <Dialog.Title>Subtitle preview</Dialog.Title>
      <Dialog.Description class="truncate">{label}</Dialog.Description>
    </Dialog.Header>

    {#if preview}
      {@const p = preview}
      <div class="flex flex-wrap items-center gap-x-3 gap-y-2">
        <div class="readout flex flex-1 flex-wrap gap-x-3 text-sm text-muted-foreground">
          <span class="text-foreground">{p.cues.length.toLocaleString()} {noun}</span>
          {#if p.kind === 'image' || p.forced}<span>{p.forced.toLocaleString()} forced</span>{/if}
          {#if span}<span>{span}</span>{/if}
          {#if p.number !== null}
            <Tip text="Read through the MKV's index instead of the whole file">
              <span>read {bytes(p.bytes_read)} of {bytes(p.file_bytes)} in {p.seconds.toFixed(1)} s</span>
            </Tip>
          {/if}
        </div>
        {#if p.kind === 'text'}
          <div class="relative w-56">
            <SearchIcon
              class="pointer-events-none absolute top-1/2 left-2 size-3.5 -translate-y-1/2 text-muted-foreground"
            />
            <Input class="h-8 pl-7" placeholder="Search lines" aria-label="Search lines" bind:value={search} />
          </div>
        {/if}
        {#if p.forced && p.forced < p.cues.length}
          <Toggle variant="outline" size="sm" bind:pressed={forcedOnly}>Forced only</Toggle>
        {/if}
        {#if p.save_paths.length}
          <Tip
            text={savedPaths.length
              ? savedPaths.join('\n')
              : `Writes ${p.save_paths.map(basename).join(' and ')} next to the source (${bytes(p.save_bytes)})${p.kind === 'image' ? ', for an OCR tool' : ''}`}
          >
            <Button variant="outline" size="sm" disabled={saving} onclick={() => save()}>
              {#if savedPaths.length}<CheckIcon />Saved {saveLabel}{:else}<FileDownIcon />Save {saveLabel}{/if}
            </Button>
          </Tip>
        {/if}
        {#if p.forced_save_paths.length}
          <!-- A full track with forced captions in it: those alone, for an OCR tool's forced subtitle -->
          <Tip
            text={forcedPaths.length
              ? forcedPaths.join('\n')
              : `Writes the ${p.forced.toLocaleString()} forced captions alone to ${p.forced_save_paths.map(basename).join(' and ')} (${bytes(p.forced_save_bytes)}), for an OCR tool`}
          >
            <Button variant="outline" size="sm" disabled={saving} onclick={() => save(true)}>
              {#if forcedPaths.length}<CheckIcon />Saved forced{:else}<FileDownIcon />Save forced{/if}
            </Button>
          </Tip>
        {/if}
      </div>

      {#if p.cues.length}
        <!-- Where the cues fall in the movie: a forced track that's only the opening credits shows at once -->
        <Tip text="Where the {noun} fall in the source. Click to go to one.">
          <button
            type="button"
            class="relative h-5 w-full cursor-pointer overflow-hidden rounded-md border bg-muted/50"
            aria-label="Timeline: go to the {noun.slice(0, -1)} nearest a time"
            onclick={jump}
          >
            {#each rows as c (c.n)}
              <span
                class="absolute inset-y-0.5 min-w-px rounded-[1px] {c.forced
                  ? 'bg-warning'
                  : 'bg-primary/70'} {filtered && !shownSet.has(c.n) ? 'opacity-20' : ''}"
                style:left={pct(c.start_ms)}
                style:width={pct(end(c) - c.start_ms)}
              ></span>
            {/each}
          </button>
        </Tip>
      {/if}
      {#if styles.length > 1}
        <!-- An ASS track's styles by how many lines each has: "Signs 45" says what a Signs & Songs track holds -->
        <div class="flex max-h-20 flex-wrap gap-1.5 overflow-auto" role="group" aria-label="Show one style's lines">
          {#each styles as [name, count] (name)}
            <Toggle
              variant="outline"
              size="sm"
              class="h-7 px-2 text-xs"
              pressed={style === name}
              onPressedChange={(on) => (style = on ? name : null)}
              >{name || '(no style)'}<span class="readout text-muted-foreground">{count.toLocaleString()}</span></Toggle
            >
          {/each}
        </div>
      {/if}
      {#if savedPaths.length || forcedPaths.length}
        {@const all = [...savedPaths, ...forcedPaths]}
        <p class="truncate text-xs text-muted-foreground" title={all.join('\n')}>{all.join(' · ')}</p>
      {/if}
    {/if}

    <div class="relative min-h-64 overflow-hidden rounded-lg border bg-muted/50">
      {#if error}
        <div class="flex h-64 flex-col items-center justify-center gap-3 p-4 text-center">
          <p class="text-destructive">{error}</p>
          <Button variant="outline" size="sm" onclick={() => load(id, key)}><RotateCwIcon />Try again</Button>
        </div>
      {:else if preview}
        {@const p = preview}
        {#if shown.length}
          <ol bind:this={list} class="h-[58vh] space-y-2 overflow-auto p-2">
            {#each shown as c (c.n)}
              <li
                data-cue={c.n}
                class="flex items-start gap-3 rounded-md p-1 transition-colors {lit === c.n ? 'bg-primary/15' : ''}"
              >
                <div class="readout w-44 shrink-0 pt-1 text-xs text-muted-foreground">
                  <div class="text-foreground">{c.n + 1}</div>
                  <div>{times(c)}</div>
                  {#if c.forced}<Badge variant="secondary" class="mt-1">forced</Badge>{/if}
                  {#if c.box && p.canvas.width && p.canvas.height}
                    <!-- Where it sits on the picture: top for signs, bottom for dialogue -->
                    <Tip text="Where it sits on the picture">
                      <svg
                        class="mt-1.5 h-[27px] w-12 rounded-[2px] border border-border bg-neutral-900"
                        viewBox="0 0 {p.canvas.width} {p.canvas.height}"
                        preserveAspectRatio="none"
                        aria-hidden="true"
                      >
                        <rect x={c.box.x} y={c.box.y} width={c.box.width} height={c.box.height} class="fill-primary" />
                      </svg>
                    </Tip>
                  {/if}
                </div>
                {#if p.kind === 'image'}
                  <!-- Subtitles are drawn for a dark picture: always a dark backdrop, in either theme. -->
                  <div class="min-w-0 flex-1 rounded-md bg-neutral-900 p-2">
                    <img
                      src={api.subtitleImage(id, key, c.n)}
                      alt="Caption {c.n + 1}"
                      width={c.box?.width}
                      height={c.box?.height}
                      loading="lazy"
                      class="h-auto max-h-40 w-auto max-w-full object-contain"
                    />
                  </div>
                {:else}
                  <div class="min-w-0 flex-1 pt-1 text-sm">
                    {#if c.style}<div class="text-xs text-muted-foreground">{c.style}</div>{/if}
                    <div class="whitespace-pre-line wrap-anywhere">{c.text || '—'}</div>
                  </div>
                {/if}
              </li>
            {/each}
          </ol>
        {:else}
          <p class="flex h-64 items-center justify-center text-sm text-muted-foreground">
            {p.cues.length ? `No ${noun} match.` : `No ${noun} in this track.`}
          </p>
        {/if}
      {:else if slow}
        <div class="flex h-64 items-center justify-center gap-2 text-muted-foreground" aria-live="polite">
          <LoaderCircleIcon class="size-5 animate-spin" />Reading the subtitles…
        </div>
      {/if}
    </div>
  </Dialog.Content>
</Dialog.Root>
