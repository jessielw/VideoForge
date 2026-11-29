<script lang="ts">
  // Tools › Batch extract: gMKVExtract over many MKVs. Add files or folders (Browse, or paste paths), tick what
  // to write (by hand, per file, or every match of the filter: type, language, format, name), and extract next to
  // each source or into one folder. Subtitle tracks the index covers are read in seconds ("Fast"); audio, video
  // and subtitle tracks without index entries need mkvextract to read the whole file ("Full read"). The run
  // goes on beside the queue, and the list stays while the app is open.
  import { onMount } from 'svelte'
  import AudioLinesIcon from '@lucide/svelte/icons/audio-lines'
  import BookmarkIcon from '@lucide/svelte/icons/bookmark'
  import CaptionsIcon from '@lucide/svelte/icons/captions'
  import CheckIcon from '@lucide/svelte/icons/check'
  import FilmIcon from '@lucide/svelte/icons/film'
  import FolderOpenIcon from '@lucide/svelte/icons/folder-open'
  import HourglassIcon from '@lucide/svelte/icons/hourglass'
  import LoaderIcon from '@lucide/svelte/icons/loader-circle'
  import PaperclipIcon from '@lucide/svelte/icons/paperclip'
  import TagIcon from '@lucide/svelte/icons/tag'
  import TriangleAlertIcon from '@lucide/svelte/icons/triangle-alert'
  import XIcon from '@lucide/svelte/icons/x'
  import ZapIcon from '@lucide/svelte/icons/zap'
  import { Badge } from '$lib/components/ui/badge'
  import { Button } from '$lib/components/ui/button'
  import { Checkbox } from '$lib/components/ui/checkbox'
  import { Input } from '$lib/components/ui/input'
  import { NativeSelect } from '$lib/components/ui/native-select'
  import { pathDrop } from '../lib/dropPaths.svelte'
  import { extractTool as x, extractable, KIND_LABEL } from '../lib/extract.svelte'
  import { basename, bytes, languageName, percent, plural } from '../lib/format'
  import type { ExtractItem, ExtractKind, ExtractSource } from '../lib/types'
  import FileBrowser from './FileBrowser.svelte'
  import Tip from './Tip.svelte'

  const EXTENSIONS = ['.mkv', '.mka', '.mks', '.mk3d', '.webm']
  const ICONS: Record<ExtractKind, typeof FilmIcon> = {
    video: FilmIcon,
    audio: AudioLinesIcon,
    subtitles: CaptionsIcon,
    attachment: PaperclipIcon,
    chapters: BookmarkIcon,
    tags: TagIcon,
  }

  let browsing = $state<'files' | 'folder' | null>(null)

  onMount(() => void x.load())
  // the output options are remembered in this browser
  $effect(() => {
    void [x.where, x.folder, x.chapters, x.overwrite]
    x.saveOptions()
  })

  const picks = $derived(x.chosen.reduce((n, f) => n + f.keys.length, 0))
  const canStart = $derived(!x.run.running && picks > 0 && (x.where === 'source' || !!x.folder.trim()))

  function title(i: ExtractItem): string {
    if (i.kind === 'attachment') return i.name || `Attachment ${i.id}`
    if (i.kind === 'chapters') return 'Chapters'
    if (i.kind === 'tags') return 'Tags'
    return `Track ${i.id}`
  }

  function details(i: ExtractItem): string {
    if (i.kind === 'attachment') return [i.codec, i.size != null ? bytes(i.size) : ''].filter(Boolean).join(' · ')
    if (i.kind === 'chapters' || i.kind === 'tags') return `${i.entries} ${i.entries === 1 ? 'entry' : 'entries'}`
    const flags = [i.default ? 'default' : '', i.forced ? 'forced' : ''].filter(Boolean).join(', ')
    return [i.format || i.codec, languageName(i.language), i.name ? `"${i.name}"` : '', flags]
      .filter(Boolean)
      .join(' · ')
  }

  function fileState(f: ExtractSource) {
    const ok = f.items.filter(extractable)
    const on = ok.filter((i) => x.isPicked(f.path, i.key)).length
    return { all: ok.length > 0 && on === ok.length, some: on > 0 && on < ok.length, on, count: ok.length }
  }

  function pickedFolder(paths: string[]) {
    browsing = null
    if (paths[0]) x.folder = paths[0]
  }
</script>

<div class="flex h-full min-h-0 flex-col gap-3">
  <div class="flex flex-wrap items-center gap-x-3 gap-y-2">
    <Button variant="outline" onclick={() => (browsing = 'files')}><FolderOpenIcon />Add files…</Button>
    <span class="text-xs text-muted-foreground">
      Or paste paths into the list (Explorer: select, Ctrl+Shift+C, then Ctrl+V). A folder adds the MKVs in it.
    </span>
    {#if x.identifying}
      <span class="flex items-center gap-1.5 text-xs text-info"
        ><LoaderIcon class="size-3.5 animate-spin" />Reading files…</span
      >
    {/if}
    {#if x.files.length}
      <Button variant="ghost" class="ml-auto" disabled={x.run.running} onclick={() => x.clear()}>Clear list</Button>
    {/if}
  </div>

  {#if x.files.length}
    <div class="flex flex-wrap items-center gap-2 rounded-lg border bg-card p-2" role="group" aria-label="Select by">
      <NativeSelect size="sm" bind:value={x.filter.kind} aria-label="Type">
        <option value="">Any type</option>
        {#each x.choices.kinds as k (k.value)}<option value={k.value}>{KIND_LABEL[k.value]} ({k.count})</option>{/each}
      </NativeSelect>
      <NativeSelect size="sm" bind:value={x.filter.language} aria-label="Language">
        <option value="">Any language</option>
        {#each x.choices.languages as l (l.value)}<option value={l.value}>{l.label} ({l.count})</option>{/each}
      </NativeSelect>
      <NativeSelect size="sm" bind:value={x.filter.format} aria-label="Format">
        <option value="">Any format</option>
        {#each x.choices.formats as f (f.value)}<option value={f.value}>{f.value} ({f.count})</option>{/each}
      </NativeSelect>
      <Input
        class="h-7 w-44 text-[0.8rem]"
        placeholder="Name has…"
        aria-label="Name has"
        list="extract-names"
        bind:value={x.filter.name}
      />
      <datalist id="extract-names">
        {#each x.choices.names as n (n.value)}<option value={n.value}></option>{/each}
      </datalist>
      <Tip text="Tick every item the filter matches, in every file">
        <Button size="sm" disabled={!x.matching.length} onclick={() => x.applyFilter(true)}
          >Tick {x.matching.length}</Button
        >
      </Tip>
      <Button size="sm" variant="outline" disabled={!x.matching.length} onclick={() => x.applyFilter(false)}
        >Untick {x.matching.length}</Button
      >
      <Button size="sm" variant="ghost" class="ml-auto" disabled={!picks} onclick={() => x.clearPicks()}
        >Untick all</Button
      >
    </div>
  {/if}

  <!-- svelte-ignore a11y_no_noninteractive_tabindex (focusable to take pasted paths) -->
  <div
    class="min-h-0 flex-1 overflow-auto rounded-lg border outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
    tabindex="0"
    role="region"
    aria-label="Files to extract from"
    use:pathDrop={{ rule: { mode: 'files', extensions: EXTENSIONS, label: 'Batch extract' }, accept: (p) => x.add(p) }}
  >
    {#each x.files as f (f.path)}
      {@const s = fileState(f)}
      {@const r = x.runOf(f.path)}
      <section class="border-b last:border-b-0" aria-label={basename(f.path)}>
        <div class="sticky top-0 z-10 flex items-center gap-2 border-b bg-muted px-3 py-1.5">
          <Checkbox
            checked={s.all}
            indeterminate={s.some}
            disabled={!s.count}
            aria-label="Everything in {basename(f.path)}"
            onCheckedChange={(on) => x.setFile(f.path, on === true)}
          />
          <Tip class="min-w-0 flex-1" text={f.path}>
            <span class="truncate text-sm font-medium">{basename(f.path)}</span>
          </Tip>
          {#if s.on}<span class="shrink-0 text-xs text-muted-foreground tabular-nums">{s.on} of {s.count}</span>{/if}
          {#if r?.status === 'queued'}
            <span class="shrink-0 text-xs text-muted-foreground">Waiting</span>
          {:else if r?.status === 'running'}
            <div class="flex shrink-0 items-center gap-2 text-xs text-info tabular-nums">
              <div class="h-1.5 w-24 overflow-hidden rounded bg-background">
                <div class="h-full bg-info" style="width: {r.fraction * 100}%"></div>
              </div>
              {percent(r.fraction)}
            </div>
          {:else if r?.status === 'done'}
            <Tip
              class="shrink-0 text-xs text-success"
              text={[
                ...r.written.map((p) => `Written: ${p}`),
                ...r.kept.map((p) => `There already, kept: ${p}`),
                ...r.fell_back.map((m) => `Index read failed, mkvextract read the file: ${m}`),
              ].join('\n')}
            >
              <CheckIcon class="mr-1 size-3.5" />{r.written.length} written{r.kept.length
                ? ` · ${r.kept.length} kept`
                : ''}{#if r.fell_back.length}<TriangleAlertIcon class="ml-1 size-3.5 text-warning" />{/if}
            </Tip>
          {:else if r?.status === 'failed'}
            <Tip class="min-w-0 shrink text-xs text-destructive" text={r.error}>
              <span class="truncate">Failed: {r.error}</span>
            </Tip>
          {:else if r?.status === 'canceled'}
            <span class="shrink-0 text-xs text-muted-foreground">Canceled</span>
          {/if}
          <Tip text="Remove from the list">
            <Button
              variant="ghost"
              size="icon-xs"
              disabled={x.run.running}
              aria-label="Remove {basename(f.path)}"
              onclick={() => x.remove(f.path)}><XIcon /></Button
            >
          </Tip>
        </div>
        {#if f.error}<p class="px-3 py-2 text-sm text-destructive">{f.error}</p>{/if}
        <ul>
          {#each f.items as i (i.key)}
            {@const Icon = ICONS[i.kind]}
            {@const ok = extractable(i)}
            <li>
              <label
                class="flex items-center gap-3 px-3 py-1 text-sm {ok
                  ? 'cursor-pointer hover:bg-muted/40'
                  : 'text-muted-foreground'}"
              >
                <Checkbox
                  checked={x.isPicked(f.path, i.key)}
                  disabled={!ok}
                  onCheckedChange={(on) => x.toggle(f.path, i.key, on === true)}
                />
                <Tip class="shrink-0 text-muted-foreground" text={KIND_LABEL[i.kind]}
                  ><Icon class="size-4" aria-hidden="true" /></Tip
                >
                <span class="min-w-0 flex-1 truncate">
                  <span class="font-medium">{title(i)}</span>
                  <span class="text-muted-foreground">{details(i)}</span>
                </span>
                {#if !ok}
                  <Tip text="mkvextract has no file format for {i.codec}">
                    <Badge variant="outline">Can't extract</Badge>
                  </Tip>
                {:else if i.fast}
                  <Tip text="Read through the file's index: seconds, even for a remux on a network share">
                    <Badge variant="outline" class="border-success/40 bg-success/10 text-success"><ZapIcon />Fast</Badge
                    >
                  </Tip>
                {:else if i.full_read}
                  <Tip
                    text={i.kind === 'subtitles'
                      ? 'This track has no index entries, so mkvextract reads the whole file for it. Remuxing it with mkvmerge adds them.'
                      : 'mkvextract reads the whole file for this track. Every track taken from one file shares that one read.'}
                  >
                    <Badge variant="outline" class="text-muted-foreground"><HourglassIcon />Full read</Badge>
                  </Tip>
                {/if}
              </label>
            </li>
          {/each}
        </ul>
      </section>
    {:else}
      <div class="flex h-full min-h-40 flex-col items-center justify-center gap-2 p-6 text-center">
        <p class="text-sm font-medium">No files yet</p>
        <p class="max-w-md text-sm text-muted-foreground">
          Add MKVs with <b>Add files…</b>, or paste their paths here. Then tick what to write out, by hand or with the
          filter (for example every English ASS track).
        </p>
      </div>
    {/each}
  </div>

  <div class="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg border bg-card p-3 text-sm">
    <label class="flex items-center gap-2">
      <span class="text-muted-foreground">Write to</span>
      <NativeSelect size="sm" bind:value={x.where}>
        <option value="source">Next to each source</option>
        <option value="folder">One folder</option>
      </NativeSelect>
    </label>
    {#if x.where === 'folder'}
      <div class="flex min-w-0 items-center gap-2">
        <Input
          class="h-7 w-72 min-w-0 text-[0.8rem]"
          placeholder="Folder"
          aria-label="Output folder"
          bind:value={x.folder}
        />
        <Button size="sm" variant="outline" onclick={() => (browsing = 'folder')}><FolderOpenIcon />Browse…</Button>
      </div>
    {/if}
    <label class="flex items-center gap-2">
      <span class="text-muted-foreground">Chapters as</span>
      <NativeSelect size="sm" bind:value={x.chapters}>
        <option value="xml">XML</option>
        <option value="ogm">OGM text</option>
      </NativeSelect>
    </label>
    <label class="flex items-center gap-2">
      <Checkbox bind:checked={x.overwrite} />
      Replace files already there
    </label>

    <div class="ml-auto flex items-center gap-3">
      {#if x.run.running}
        <div class="flex items-center gap-2 text-xs text-info tabular-nums">
          <div class="h-1.5 w-40 overflow-hidden rounded bg-muted">
            <div class="h-full bg-info" style="width: {x.progress * 100}%"></div>
          </div>
          {percent(x.progress)}
        </div>
        <Button variant="outline" onclick={() => x.cancel()}>Cancel</Button>
      {:else}
        {#if picks}
          <span class="text-xs text-muted-foreground">
            {plural(picks, 'item')} from {plural(x.chosen.length, 'file')}{#if x.fullReads}<span class="text-warning"
                >{` · ${x.fullReads} need${x.fullReads === 1 ? 's' : ''} a full read`}</span
              >{/if}
          </span>
        {/if}
        <Button disabled={!canStart} onclick={() => x.start()}>Extract</Button>
      {/if}
    </div>
  </div>
</div>

{#if browsing === 'files'}
  <FileBrowser
    title="Add MKVs"
    extensions={EXTENSIONS}
    onpick={(paths) => {
      browsing = null
      void x.add(paths)
    }}
    onclose={() => (browsing = null)}
  />
{:else if browsing === 'folder'}
  <FileBrowser title="Output folder" mode="folder" onpick={pickedFolder} onclose={() => (browsing = null)} />
{/if}
