<script lang="ts">
  // Tools › Batch index: index many sources ahead of their jobs. Add files or folders (a folder adds its subfolders'
  // too: a movie per folder), tick the source filters, and index. Each index goes in the source's work folder,
  // where a job made later finds it. A source a job is queued, running or indexing on is skipped; while the tool
  // indexes a source, its jobs can't be queued. The run goes on beside the queue, and the list stays while the app
  // is open.
  import { onMount } from 'svelte'
  import CheckIcon from '@lucide/svelte/icons/check'
  import DatabaseZapIcon from '@lucide/svelte/icons/database-zap'
  import FileVideoIcon from '@lucide/svelte/icons/file-video-camera'
  import FolderOpenIcon from '@lucide/svelte/icons/folder-open'
  import LoaderIcon from '@lucide/svelte/icons/loader-circle'
  import XIcon from '@lucide/svelte/icons/x'
  import { Badge } from '$lib/components/ui/badge'
  import { Button } from '$lib/components/ui/button'
  import { Checkbox } from '$lib/components/ui/checkbox'
  import { INDEX_FILTERS, filterLabel, indexTool as t } from '../lib/batchIndex.svelte'
  import { pathDrop } from '../lib/dropPaths.svelte'
  import { basename, percent, plural } from '../lib/format'
  import FileBrowser from './FileBrowser.svelte'
  import Tip from './Tip.svelte'

  const EXTENSIONS = ['.mkv', '.mp4', '.m4v', '.m2ts', '.mts', '.ts']

  let browsing = $state(false)

  onMount(() => void t.load())
  // the options are remembered in this browser
  $effect(() => {
    void [t.filters, t.replace]
    t.saveOptions()
  })

  const canStart = $derived(!t.run.running && t.filters.length > 0 && t.toBuild > 0)
  const parent = (path: string) => basename(path.replace(/[\\/][^\\/]*$/, ''))
  const stem = (name: string) => name.replace(/\.[^.]*$/, '')
  const plain = (text: string) => text.toLowerCase().replace(/[^a-z0-9]/g, '')
  /** The file's folder, unless it only repeats the file's name (a movie in its own folder). */
  function folder(path: string): string {
    const dir = parent(path)
    const a = plain(dir)
    const b = plain(stem(basename(path)))
    return a && !b.startsWith(a) && !a.startsWith(b) ? dir : ''
  }
</script>

<div class="flex h-full min-h-0 flex-col gap-3">
  <div class="flex flex-wrap items-center gap-x-3 gap-y-2">
    <Button variant="outline" onclick={() => (browsing = true)}><FolderOpenIcon />Add files…</Button>
    <span class="text-xs text-muted-foreground">
      Or paste paths into the list (Explorer: select, Ctrl+Shift+C, then Ctrl+V). A folder adds the videos in it and in
      its subfolders.
    </span>
    {#if t.listing}
      <span class="flex items-center gap-1.5 text-xs text-info"
        ><LoaderIcon class="size-3.5 animate-spin" />Finding files…</span
      >
    {/if}
    {#if t.files.length}
      <Button variant="ghost" class="ml-auto" disabled={t.run.running} onclick={() => t.clear()}>Clear list</Button>
    {/if}
  </div>

  <!-- svelte-ignore a11y_no_noninteractive_tabindex (focusable to take pasted paths) -->
  <div
    class="min-h-0 flex-1 overflow-auto rounded-lg border outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
    tabindex="0"
    role="region"
    aria-label="Files to index"
    use:pathDrop={{ rule: { mode: 'files', extensions: EXTENSIONS, label: 'Batch index' }, accept: (p) => t.add(p) }}
  >
    <ul class={t.files.length ? '' : 'h-full'}>
      {#each t.files as f (f.path)}
        {@const r = t.runOf(f.path)}
        {@const dir = folder(f.path)}
        <li
          class="flex items-center gap-3 border-b px-3 py-2 text-sm transition-colors last:border-b-0 {r?.status ===
          'running'
            ? 'bg-info/5'
            : 'hover:bg-muted/40'}"
        >
          {#if r?.status === 'running'}
            <LoaderIcon class="size-4 shrink-0 animate-spin text-info" aria-hidden="true" />
          {:else}
            <FileVideoIcon class="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
          {/if}
          <Tip class="min-w-0 flex-1" text={f.path}>
            <span class="block truncate">
              <span class="font-medium">{basename(f.path)}</span>
              {#if dir}<span class="ml-1.5 text-xs text-muted-foreground">in {dir}</span>{/if}
            </span>
          </Tip>
          <span class="flex shrink-0 gap-1">
            {#each f.indexed as id (id)}
              <Tip text="Indexed with {filterLabel(id)}">
                <Badge variant="outline" class="border-success/40 bg-success/10 text-success">{filterLabel(id)}</Badge>
              </Tip>
            {/each}
          </span>
          <div class="flex min-w-16 shrink-0 justify-end">
            {#if r?.status === 'queued'}
              <span class="text-xs text-muted-foreground">Waiting</span>
            {:else if r?.status === 'running'}
              <div class="flex items-center gap-2 text-xs text-info tabular-nums">
                <div class="h-1.5 w-24 overflow-hidden rounded-full bg-muted">
                  <div class="h-full rounded-full bg-info transition-[width]" style="width: {r.fraction * 100}%"></div>
                </div>
                <span class="w-10 text-right">{percent(r.fraction)}</span>
              </div>
            {:else if r?.status === 'done'}
              <Tip
                class="text-xs text-success"
                text={[
                  r.built.length ? `Indexed: ${r.built.map(filterLabel).join(', ')}` : '',
                  r.kept.length ? `There already, kept: ${r.kept.map(filterLabel).join(', ')}` : '',
                ]
                  .filter(Boolean)
                  .join('\n')}
              >
                <CheckIcon class="mr-1 size-3.5" />{r.built.length ? 'Indexed' : 'Kept'}
              </Tip>
            {:else if r?.status === 'skipped'}
              <Tip class="min-w-0 text-xs text-warning" text={r.error}>
                <span class="truncate">Skipped: {r.error}</span>
              </Tip>
            {:else if r?.status === 'failed'}
              <Tip class="min-w-0 text-xs text-destructive" text={r.error}>
                <span class="truncate">Failed: {r.error}</span>
              </Tip>
            {:else if r?.status === 'canceled'}
              <span class="text-xs text-muted-foreground">Canceled</span>
            {/if}
          </div>
          <Tip
            text={r?.status === 'running'
              ? 'Being indexed: Cancel stops the batch'
              : t.run.running && r?.status === 'queued'
                ? 'Take out of the batch'
                : 'Remove from the list'}
          >
            <Button
              variant="ghost"
              size="icon-xs"
              disabled={!t.removable(f.path)}
              aria-label="Remove {basename(f.path)}"
              onclick={() => t.remove(f.path)}><XIcon /></Button
            >
          </Tip>
        </li>
      {:else}
        <li class="flex h-full min-h-40 flex-col items-center justify-center gap-2 p-6 text-center">
          <DatabaseZapIcon class="mb-1 size-8 text-muted-foreground/60" aria-hidden="true" />
          <p class="text-sm font-medium">No files yet</p>
          <p class="max-w-md text-sm text-muted-foreground">
            Add a season's folder, or a folder of movies in folders of their own, with <b>Add files…</b>, or paste their
            paths here. Each index goes in the source's work folder, so its jobs open at once.
          </p>
        </li>
      {/each}
    </ul>
  </div>

  <div class="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg border bg-card p-3 text-sm">
    <span class="text-muted-foreground">Index with</span>
    {#each INDEX_FILTERS as f (f.id)}
      <label class="flex items-center gap-2" title={f.title}>
        <Checkbox
          checked={t.filters.includes(f.id)}
          disabled={t.run.running}
          onCheckedChange={(on) => t.setFilter(f.id, on === true)}
        />
        {f.label}
      </label>
    {/each}
    <span class="h-5 w-px bg-border max-sm:hidden" aria-hidden="true"></span>
    <label class="flex items-center gap-2">
      <Checkbox bind:checked={t.replace} disabled={t.run.running} />
      Replace indexes already there
    </label>

    <div class="ml-auto flex items-center gap-3">
      {#if t.run.running}
        <div class="flex items-center gap-2 text-xs text-info tabular-nums">
          <div class="h-1.5 w-40 overflow-hidden rounded-full bg-muted">
            <div class="h-full rounded-full bg-info transition-[width]" style="width: {t.progress * 100}%"></div>
          </div>
          {percent(t.progress)}
        </div>
        <Button variant="outline" onclick={() => t.cancel()}>Cancel</Button>
      {:else}
        {#if t.files.length}
          <span class="text-xs text-muted-foreground">
            {t.toBuild ? `${plural(t.toBuild, 'file')} to index` : 'Every file is indexed already'}
          </span>
        {/if}
        <Button disabled={!canStart} onclick={() => t.start()}>Index</Button>
      {/if}
    </div>
  </div>
</div>

{#if browsing}
  <FileBrowser
    title="Add videos or folders"
    extensions={EXTENSIONS}
    onpick={(paths) => {
      browsing = false
      void t.add(paths)
    }}
    onclose={() => (browsing = false)}
  />
{/if}
