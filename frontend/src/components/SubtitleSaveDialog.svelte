<script lang="ts">
  // Save several of the source's subtitle tracks next to it at once, as the preview's Save does one: each read
  // through the MKV's index (seconds, where mkvextract reads the whole file), written with gMKVExtract's names
  // and byte for byte what mkvextract writes. Image tracks are ticked to start with: they're what an OCR tool
  // wants. "Forced captions alone too" adds a "_forced" file for a track that mixes them (the server keeps the
  // track it just read, so that costs no second read). Closing the dialog doesn't stop a run. "Save to" can be
  // another folder (a local disk to OCR from), kept for next time; pairing only finds files next to the source.
  import CheckIcon from '@lucide/svelte/icons/check'
  import FileDownIcon from '@lucide/svelte/icons/file-down'
  import FolderOpenIcon from '@lucide/svelte/icons/folder-open'
  import LoaderCircleIcon from '@lucide/svelte/icons/loader-circle'
  import { toast } from 'svelte-sonner'
  import { Badge } from '$lib/components/ui/badge'
  import { Button } from '$lib/components/ui/button'
  import { Checkbox } from '$lib/components/ui/checkbox'
  import * as Dialog from '$lib/components/ui/dialog'
  import { api } from '../lib/api'
  import { basename, languageName } from '../lib/format'
  import type { JobDetail, SubTrack } from '../lib/types'
  import FileBrowser from './FileBrowser.svelte'
  import Tip from './Tip.svelte'

  let { open = $bindable(false), job, tracks }: { open?: boolean; job: JobDetail; tracks: SubTrack[] } = $props()

  type Status = { state: 'waiting' | 'saving' | 'done' | 'error'; paths: string[]; note: string }
  const IMAGE = ['pgs', 'vobsub']
  const isImage = (t: SubTrack) => IMAGE.includes(t.format)

  let picked = $state<Record<string, boolean>>({})
  let forcedToo = $state(true)
  let status = $state<Record<string, Status>>({})
  let running = $state(false)
  const FOLDER_KEY = 'videoforge.subtitleSaveFolder'
  let folder = $state<string | null>(localStorage.getItem(FOLDER_KEY)) // null: next to the source
  let browsing = $state(false)
  const sourceDir = $derived(job.spec.inputs.source.replace(/[\\/][^\\/]*$/, ''))

  function setFolder(path: string | null) {
    folder = path
    if (path) localStorage.setItem(FOLDER_KEY, path)
    else localStorage.removeItem(FOLDER_KEY)
  }

  const chosen = $derived(tracks.filter((t) => picked[t.key]))
  const finished = $derived(Object.values(status).filter((s) => s.state === 'done' || s.state === 'error').length)

  // Each opening starts from the image tracks ticked; a run still going (or just finished) keeps its rows
  let wasOpen = false
  $effect(() => {
    if (open && !wasOpen && !running) {
      picked = Object.fromEntries(tracks.map((t) => [t.key, isImage(t)]))
      status = {}
    }
    wasOpen = open
  })

  function pick(which: 'all' | 'image' | 'none') {
    picked = Object.fromEntries(tracks.map((t) => [t.key, which === 'all' || (which === 'image' && isImage(t))]))
  }

  async function saveOne(t: SubTrack): Promise<Status> {
    const r = await api.saveSubtitles(job.id, t.key, false, folder)
    const paths = [...r.paths]
    let written = r.written
    if (forcedToo && isImage(t)) {
      const p = await api.subtitlePreview(job.id, t.key) // kept by the server: no second read
      if (p.forced_save_paths.length) {
        const f = await api.saveSubtitles(job.id, t.key, true, folder)
        paths.push(...f.paths)
        written ||= f.written
      }
    }
    return { state: 'done', paths, note: written ? '' : 'already there' }
  }

  async function run() {
    const queue = chosen
    running = true
    status = Object.fromEntries(queue.map((t) => [t.key, { state: 'waiting', paths: [], note: '' }]))
    let failed = 0
    let files = 0
    for (const t of queue) {
      status[t.key] = { state: 'saving', paths: [], note: '' }
      try {
        status[t.key] = await saveOne(t)
        files += status[t.key].paths.length
      } catch (e) {
        failed++
        status[t.key] = { state: 'error', paths: [], note: e instanceof Error ? e.message : String(e) }
      }
    }
    running = false
    const saved = `${queue.length - failed} of ${queue.length} ${queue.length === 1 ? 'track' : 'tracks'} (${files} ${files === 1 ? 'file' : 'files'}) ${folder ? `to ${folder}` : 'next to the source'}`
    if (failed) toast.error(`Saved ${saved}. ${failed} couldn't be saved: see Save tracks.`)
    else toast.success(`Saved ${saved}`)
  }

  const label = (t: SubTrack) =>
    `#${t.id} ${t.format.toUpperCase()} · ${languageName(t.language)}${t.title ? ` · ${t.title}` : ''}`
</script>

<Dialog.Root bind:open>
  <Dialog.Content class="flex max-h-[90vh] flex-col sm:max-w-3xl">
    <Dialog.Header>
      <Dialog.Title>Save subtitle tracks</Dialog.Title>
      <Dialog.Description>
        Writes each track next to the source with gMKVExtract's names, byte for byte what mkvextract writes, reading
        only the track through the MKV's index. Image tracks (PGS, VobSub) are for an OCR tool.
      </Dialog.Description>
    </Dialog.Header>

    <div class="flex flex-wrap items-center gap-2 text-sm">
      <span class="text-muted-foreground">Tick:</span>
      <Button variant="outline" size="sm" disabled={running} onclick={() => pick('image')}>Image tracks</Button>
      <Button variant="outline" size="sm" disabled={running} onclick={() => pick('all')}>All</Button>
      <Button variant="outline" size="sm" disabled={running} onclick={() => pick('none')}>None</Button>
      <Tip
        text="For a PGS or VobSub track with both forced and other captions, also write the forced ones alone (…_forced.sup), which pairing reads as forced"
      >
        <label class="ml-auto flex items-center gap-2">
          <Checkbox bind:checked={forcedToo} disabled={running} />Forced captions alone too
        </label>
      </Tip>
    </div>

    <div class="flex min-w-0 items-center gap-2 text-sm">
      <span class="shrink-0 text-muted-foreground">Save to:</span>
      <span class="readout min-w-0 truncate" title={folder ?? sourceDir}>{folder ?? 'next to the source'}</span>
      <Button variant="outline" size="sm" class="shrink-0" disabled={running} onclick={() => (browsing = true)}
        ><FolderOpenIcon />Choose folder…</Button
      >
      {#if folder}
        <Button variant="ghost" size="sm" class="shrink-0" disabled={running} onclick={() => setFolder(null)}
          >Next to the source</Button
        >
      {/if}
    </div>
    {#if folder}
      <p class="-mt-2 text-xs text-muted-foreground">
        Pairing only finds subtitle files next to the source: add ones from here to a job yourself.
      </p>
    {/if}

    <ul class="min-h-0 flex-1 space-y-1 overflow-auto rounded-lg border p-2">
      {#each tracks as t (t.key)}
        {@const s = status[t.key]}
        <li class="flex items-start gap-3 rounded-md px-1 py-1.5">
          <Checkbox
            class="mt-0.5"
            checked={!!picked[t.key]}
            onCheckedChange={(v) => (picked[t.key] = v === true)}
            disabled={running}
            aria-label="Save {label(t)}"
          />
          <div class="min-w-0 flex-1">
            <div class="flex flex-wrap items-center gap-1.5 text-sm">
              <span class="truncate">{label(t)}</span>
              {#if t.forced}<Badge variant="secondary">forced</Badge>{/if}
              {#if t.hearing_impaired}<Badge variant="secondary">SDH</Badge>{/if}
            </div>
            {#if s?.state === 'done'}
              <div class="truncate text-xs text-muted-foreground" title={s.paths.join('\n')}>
                {s.paths.map(basename).join(' · ')}{s.note ? ` (${s.note})` : ''}
              </div>
            {:else if s?.state === 'error'}
              <div class="text-xs text-destructive">{s.note}</div>
            {/if}
          </div>
          <div class="w-5 shrink-0 pt-0.5 text-muted-foreground" aria-live="polite">
            {#if s?.state === 'saving'}<LoaderCircleIcon
                class="size-4 animate-spin"
              />{:else if s?.state === 'done'}<CheckIcon class="size-4 text-primary" />{/if}
          </div>
        </li>
      {/each}
    </ul>

    <Dialog.Footer class="items-center">
      {#if running}
        <span class="readout mr-auto text-sm text-muted-foreground"
          >{finished} of {Object.keys(status).length} done…</span
        >
      {/if}
      <Button variant="outline" onclick={() => (open = false)}>Close</Button>
      <Button disabled={running || !chosen.length} onclick={run}>
        {#if running}<LoaderCircleIcon class="animate-spin" />{:else}<FileDownIcon />{/if}Save {chosen.length}
        {chosen.length === 1 ? 'track' : 'tracks'}
      </Button>
    </Dialog.Footer>
    {#if browsing}
      <FileBrowser
        title="Save subtitle tracks to"
        mode="folder"
        at={folder ?? ''}
        start={sourceDir}
        onpick={(paths) => {
          browsing = false
          if (paths[0]) setFolder(paths[0])
        }}
        onclose={() => (browsing = false)}
      />
    {/if}
  </Dialog.Content>
</Dialog.Root>
