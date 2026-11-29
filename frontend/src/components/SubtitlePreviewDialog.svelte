<script lang="ts">
  // A PGS track's captions as images, to judge whether it's worth extracting and OCRing (a "forced" track
  // that's only the opening credits, say). The server reads the track through the MKV's index (a couple of MB
  // of an 80 GB remux) and keeps it, so each image is drawn as it scrolls into view.
  import CheckIcon from '@lucide/svelte/icons/check'
  import FileDownIcon from '@lucide/svelte/icons/file-down'
  import LoaderCircleIcon from '@lucide/svelte/icons/loader-circle'
  import RotateCwIcon from '@lucide/svelte/icons/rotate-cw'
  import { toast } from 'svelte-sonner'
  import { Badge } from '$lib/components/ui/badge'
  import { Button } from '$lib/components/ui/button'
  import * as Dialog from '$lib/components/ui/dialog'
  import { Toggle } from '$lib/components/ui/toggle'
  import { api } from '../lib/api'
  import { basename, bytes, duration, languageName, timecode } from '../lib/format'
  import { LatestRequest } from '../lib/latestRequest'
  import type { JobDetail, SubTrack, SubtitlePreview } from '../lib/types'
  import Tip from './Tip.svelte'

  let { track = $bindable(null), job }: { track?: SubTrack | null; job: JobDetail } = $props()

  let preview = $state<SubtitlePreview | null>(null)
  let error = $state('')
  let slow = $state(false) // the spinner shows only past a moment: a kept track just appears
  let forcedOnly = $state(false)
  let saving = $state(false)
  let savedPath = $state('')
  let timer: ReturnType<typeof setTimeout> | undefined
  const latest = new LatestRequest()

  const id = $derived(job.id)
  const key = $derived(track?.key ?? '')
  const label = $derived.by(() => {
    if (!track) return ''
    const where = track.external_path ? basename(track.external_path) : `#${track.id} PGS`
    return `${where} · ${languageName(track.language)}${track.title ? ` · ${track.title}` : ''}`
  })

  const shown = $derived((preview?.captions ?? []).map((c, n) => ({ ...c, n })).filter((c) => !forcedOnly || c.forced))
  const span = $derived.by(() => {
    const caps = preview?.captions ?? []
    if (!caps.length) return ''
    const last = caps[caps.length - 1]
    return `${duration(caps[0].start_ms / 1000)} – ${duration((last.end_ms ?? last.start_ms) / 1000)}`
  })

  $effect(() => {
    if (key) load(id, key)
    else {
      latest.invalidate()
      clearTimeout(timer)
    }
  })

  async function load(id: string, key: string) {
    preview = null
    error = savedPath = ''
    forcedOnly = false
    slow = false
    clearTimeout(timer)
    timer = setTimeout(() => (slow = true), 150)
    const result = await latest.run(() => api.subtitlePreview(id, key))
    if (!result) return // a newer request (or closing) took over
    clearTimeout(timer)
    slow = false
    if ('error' in result) error = result.error
    else {
      preview = result.value
      if (preview.saved && preview.save_path) savedPath = preview.save_path
    }
  }

  async function save() {
    saving = true
    try {
      const r = await api.saveSup(id, key)
      savedPath = r.path
      toast.success(r.written ? `Saved ${basename(r.path)}` : `${basename(r.path)} is already there`)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    } finally {
      saving = false
    }
  }

  const times = (c: { start_ms: number; end_ms: number | null }) =>
    c.end_ms === null ? timecode(c.start_ms / 1000) : `${timecode(c.start_ms / 1000)} → ${timecode(c.end_ms / 1000)}`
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
          <span class="text-foreground">{p.captions.length.toLocaleString()} captions</span>
          <span>{p.forced.toLocaleString()} forced</span>
          {#if span}<span>{span}</span>{/if}
          <Tip text="Read through the MKV's index instead of the whole file">
            <span>read {bytes(p.bytes_read)} of {bytes(p.file_bytes)} in {p.seconds.toFixed(1)} s</span>
          </Tip>
        </div>
        {#if p.forced && p.forced < p.captions.length}
          <Toggle variant="outline" size="sm" bind:pressed={forcedOnly}>Forced only</Toggle>
        {/if}
        {#if p.save_path}
          <Tip text={savedPath || `Writes ${basename(p.save_path)} next to the source (${bytes(p.sup_bytes)})`}>
            <Button variant="outline" size="sm" disabled={saving} onclick={save}>
              {#if savedPath}<CheckIcon />Saved .sup{:else}<FileDownIcon />Save .sup{/if}
            </Button>
          </Tip>
        {/if}
      </div>
      {#if savedPath}
        <p class="truncate text-xs text-muted-foreground" title={savedPath}>{savedPath}</p>
      {/if}
    {/if}

    <div class="relative min-h-64 overflow-hidden rounded-lg border bg-muted/50">
      {#if error}
        <div class="flex h-64 flex-col items-center justify-center gap-3 p-4 text-center">
          <p class="text-destructive">{error}</p>
          <Button variant="outline" size="sm" onclick={() => load(id, key)}><RotateCwIcon />Try again</Button>
        </div>
      {:else if preview}
        {#if shown.length}
          <ol class="h-[62vh] space-y-2 overflow-auto p-2">
            {#each shown as c (c.n)}
              <li class="flex items-start gap-3">
                <div class="readout w-44 shrink-0 pt-1 text-xs text-muted-foreground">
                  <div class="text-foreground">{c.n + 1}</div>
                  <div>{times(c)}</div>
                  {#if c.forced}<Badge variant="secondary" class="mt-1">forced</Badge>{/if}
                </div>
                <!-- Subtitles are drawn for a dark picture: always a dark backdrop, in either theme. -->
                <div class="min-w-0 flex-1 rounded-md bg-neutral-900 p-2">
                  <img
                    src={api.subtitleImage(id, key, c.n)}
                    alt="Caption {c.n + 1}"
                    width={c.box.width}
                    height={c.box.height}
                    loading="lazy"
                    class="h-auto max-h-40 w-auto max-w-full object-contain"
                  />
                </div>
              </li>
            {/each}
          </ol>
        {:else}
          <p class="flex h-64 items-center justify-center text-sm text-muted-foreground">No captions in this track.</p>
        {/if}
      {:else if slow}
        <div class="flex h-64 items-center justify-center gap-2 text-muted-foreground" aria-live="polite">
          <LoaderCircleIcon class="size-5 animate-spin" />Reading the subtitles…
        </div>
      {/if}
    </div>
  </Dialog.Content>
</Dialog.Root>
