<script lang="ts">
  // Tools › Header edit: MKVToolNix's header editor over a season. Add files, tick tracks (by hand, per file, or
  // every match of the filter), set names, languages and flags on them in the form below, set the files' titles,
  // then Write: mkvpropedit rewrites each changed file's header in place (no remux: the video and audio are never copied).
  // Changes are staged first and shown on each track, so nothing touches a file before Write.
  import AudioLinesIcon from '@lucide/svelte/icons/audio-lines'
  import CaptionsIcon from '@lucide/svelte/icons/captions'
  import FilePenLineIcon from '@lucide/svelte/icons/file-pen-line'
  import FileVideoIcon from '@lucide/svelte/icons/file-video-camera'
  import FilmIcon from '@lucide/svelte/icons/film'
  import FolderOpenIcon from '@lucide/svelte/icons/folder-open'
  import LoaderIcon from '@lucide/svelte/icons/loader-circle'
  import TriangleAlertIcon from '@lucide/svelte/icons/triangle-alert'
  import Undo2Icon from '@lucide/svelte/icons/undo-2'
  import XIcon from '@lucide/svelte/icons/x'
  import { Badge } from '$lib/components/ui/badge'
  import { Button } from '$lib/components/ui/button'
  import { Checkbox } from '$lib/components/ui/checkbox'
  import { Input } from '$lib/components/ui/input'
  import { NativeSelect } from '$lib/components/ui/native-select'
  import { pathDrop } from '../lib/dropPaths.svelte'
  import { basename, languageName, percent, plural } from '../lib/format'
  import { FLAGS, headerTool as h } from '../lib/headerEdit.svelte'
  import { KIND_LABEL } from '../lib/trackFilter'
  import type { HeaderFile, HeaderTrack } from '../lib/types'
  import FileBrowser from './FileBrowser.svelte'
  import LanguagePicker from './LanguagePicker.svelte'
  import Tip from './Tip.svelte'
  import TrackFilterBar from './TrackFilterBar.svelte'

  const EXTENSIONS = ['.mkv', '.mka', '.mks', '.mk3d', '.webm']
  const ICONS = { video: FilmIcon, audio: AudioLinesIcon, subtitles: CaptionsIcon }

  let browsing = $state(false)
  const ticked = $derived(h.picked.size)
  const busy = $derived(!!h.writing)
  const formSet = $derived(
    h.form.name !== 'keep' || !!h.form.language || Object.values(h.form.flags).some((a) => a !== 'keep'),
  )

  function fileState(f: HeaderFile) {
    const on = f.tracks.filter((t) => h.isPicked(f.path, t.number)).length
    return { all: on > 0 && on === f.tracks.length, some: on > 0 && on < f.tracks.length, on }
  }

  /** The flags a row shows: the ones on, and enabled only when it's off. */
  function chips(t: HeaderTrack, path: string) {
    const now = h.effective(path, t).flags
    return FLAGS.flatMap(({ flag, short }) => {
      const was = t.flags[flag]
      const is = now[flag]
      const shown = flag === 'enabled' ? !is || !was : is || was
      if (!shown) return []
      const label = flag === 'enabled' ? 'Disabled' : short
      // "added" and "removed" read as the flag shown: for Enabled that's Disabled, the other way round
      const on = flag === 'enabled' ? !is : is
      const before = flag === 'enabled' ? !was : was
      return [{ flag, label, state: on === before ? 'same' : on ? 'added' : 'removed' }]
    })
  }
</script>

<div class="flex h-full min-h-0 flex-col gap-3">
  <div class="flex flex-wrap items-center gap-x-3 gap-y-2">
    <Button variant="outline" disabled={busy} onclick={() => (browsing = true)}><FolderOpenIcon />Add files…</Button>
    <span class="text-xs text-muted-foreground">
      Or paste paths into the list (Explorer: select, Ctrl+Shift+C, then Ctrl+V). A folder adds the MKVs in it.
    </span>
    {#if h.reading}
      <span class="flex items-center gap-1.5 text-xs text-info"
        ><LoaderIcon class="size-3.5 animate-spin" />Reading files…</span
      >
    {/if}
    {#if h.files.length}
      <Button variant="ghost" class="ml-auto" disabled={busy} onclick={() => h.clear()}>Clear list</Button>
    {/if}
  </div>

  {#if h.files.length}
    <TrackFilterBar
      bind:filter={h.filter}
      choices={h.choices}
      matching={h.matching.length}
      picked={ticked}
      ontick={(on) => h.applyFilter(on)}
      onclear={() => h.clearPicks()}
    />
  {/if}

  <!-- svelte-ignore a11y_no_noninteractive_tabindex (focusable to take pasted paths) -->
  <div
    class="min-h-0 flex-1 overflow-auto rounded-lg border outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
    tabindex="0"
    role="region"
    aria-label="Files to edit"
    use:pathDrop={{
      rule: { mode: 'files', extensions: EXTENSIONS, label: 'Header edit' },
      accept: (p) => h.add(p),
      disabled: busy,
    }}
  >
    {#each h.files as f (f.path)}
      {@const s = fileState(f)}
      {@const title = h.title(f)}
      {@const titleChanged = f.path in h.titles}
      <section class="border-b last:border-b-0" aria-label={basename(f.path)}>
        <div
          class="sticky top-0 z-10 flex flex-wrap items-center gap-x-3 gap-y-1 border-b bg-muted/80 px-3 py-2 backdrop-blur"
        >
          <Checkbox
            checked={s.all}
            indeterminate={s.some}
            disabled={!f.tracks.length}
            aria-label="Every track of {basename(f.path)}"
            onCheckedChange={(on) => h.setFile(f.path, on === true)}
          />
          <FileVideoIcon class="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
          <Tip class="min-w-0 flex-1" text={f.path}>
            <span class="block truncate text-sm font-medium">{basename(f.path)}</span>
          </Tip>
          {#if s.on}<Badge variant="secondary" class="shrink-0 tabular-nums">{s.on} of {f.tracks.length}</Badge>{/if}
          <label class="flex min-w-0 items-center gap-2 text-xs text-muted-foreground">
            Title
            <Tip text={titleChanged ? `Was: ${f.title || '(none)'}` : undefined}>
              <Input
                class="h-6 w-64 min-w-0 text-xs {titleChanged ? 'border-primary bg-primary/10' : ''}"
                placeholder="No title"
                value={title}
                disabled={busy}
                aria-label="Title of {basename(f.path)}"
                onchange={(e) => h.setTitle(f, e.currentTarget.value)}
              />
            </Tip>
          </label>
          {#if h.errors[f.path]}
            <Tip class="min-w-0 shrink text-xs text-destructive" text={h.errors[f.path]}>
              <TriangleAlertIcon class="mr-1 size-3.5" /><span class="truncate">Not written</span>
            </Tip>
          {/if}
          {#if h.changedFiles.includes(f)}
            <Tip text="Undo this file's changes">
              <Button
                variant="ghost"
                size="icon-xs"
                disabled={busy}
                aria-label="Undo the changes to {basename(f.path)}"
                onclick={() => h.discard(f.path)}><Undo2Icon /></Button
              >
            </Tip>
          {/if}
          <Tip text="Remove from the list">
            <Button
              variant="ghost"
              size="icon-xs"
              disabled={busy}
              aria-label="Remove {basename(f.path)}"
              onclick={() => h.remove(f.path)}><XIcon /></Button
            >
          </Tip>
        </div>
        {#if f.error}<p class="px-3 py-2 text-sm text-destructive">{f.error}</p>{/if}
        <ul>
          {#each f.tracks as t (t.number)}
            {@const Icon = ICONS[t.kind]}
            {@const e = h.effective(f.path, t)}
            {@const c = h.change(f.path, t.number)}
            <li>
              <label class="flex cursor-pointer items-center gap-3 py-1.5 pr-3 pl-9 text-sm hover:bg-muted/40">
                <Checkbox
                  checked={h.isPicked(f.path, t.number)}
                  onCheckedChange={(on) => h.toggle(f.path, t.number, on === true)}
                />
                <Tip class="shrink-0 text-muted-foreground" text={KIND_LABEL[t.kind]}
                  ><Icon class="size-4" aria-hidden="true" /></Tip
                >
                <span class="shrink-0 font-medium">Track {t.id}</span>
                <span class="shrink-0 text-muted-foreground">{t.format}</span>
                <Tip text={c?.language !== undefined ? `Was: ${languageName(t.language)} (${t.language})` : t.language}>
                  <span class={c?.language !== undefined ? 'rounded bg-primary/15 px-1 text-foreground' : ''}
                    >{languageName(e.language)}</span
                  >
                </Tip>
                <Tip
                  class="min-w-0"
                  text={c?.name !== undefined ? `Was: ${t.name ? `"${t.name}"` : '(no name)'}` : undefined}
                >
                  <span
                    class="truncate {c?.name !== undefined ? 'rounded bg-primary/15 px-1' : ''} {e.name
                      ? ''
                      : 'text-muted-foreground italic'}">{e.name ? `"${e.name}"` : 'no name'}</span
                  >
                </Tip>
                <span class="ml-auto flex shrink-0 flex-wrap justify-end gap-1">
                  {#each chips(t, f.path) as chip (chip.flag)}
                    <span
                      class="rounded border px-1.5 text-xs {chip.state === 'added'
                        ? 'border-primary bg-primary/15 text-foreground'
                        : chip.state === 'removed'
                          ? 'text-muted-foreground line-through'
                          : 'text-muted-foreground'}">{chip.label}</span
                    >
                  {/each}
                </span>
              </label>
            </li>
          {/each}
        </ul>
      </section>
    {:else}
      <div class="flex h-full min-h-40 flex-col items-center justify-center gap-2 p-6 text-center">
        <FilePenLineIcon class="mb-1 size-8 text-muted-foreground/60" aria-hidden="true" />
        <p class="text-sm font-medium">No files yet</p>
        <p class="max-w-md text-sm text-muted-foreground">
          Add MKVs with <b>Add files…</b>, or paste their paths here. Tick tracks, set their names, languages and flags
          below, then <b>Write</b>. Only the header is rewritten, never the video or audio.
        </p>
      </div>
    {/each}
  </div>

  {#if h.files.length}
    <div
      class="flex flex-col gap-2 rounded-lg border bg-card p-3 text-sm"
      role="group"
      aria-label="Change ticked tracks"
    >
      <div class="flex flex-wrap items-center gap-x-4 gap-y-2">
        <span class="flex items-center gap-2 font-medium"
          >Ticked tracks<Badge variant="secondary" class="tabular-nums">{ticked}</Badge></span
        >
        <label class="flex items-center gap-2">
          <span class="text-muted-foreground">Name</span>
          <NativeSelect size="sm" bind:value={h.form.name} aria-label="Name">
            <option value="keep">Keep</option>
            <option value="set">Set to</option>
            <option value="auto">From language and flags</option>
            <option value="clear">Remove</option>
          </NativeSelect>
        </label>
        {#if h.form.name === 'set'}
          <Input
            class="h-7 w-56 text-[0.8rem]"
            placeholder="Track name"
            aria-label="Track name"
            bind:value={h.form.nameText}
          />
        {/if}
        <div class="flex items-center gap-2">
          <span class="text-muted-foreground">Language</span>
          <LanguagePicker
            class="w-52"
            value={h.form.language}
            placeholder="Keep"
            clearable
            aria-label="Language"
            onchange={(v) => (h.form.language = v)}
          />
        </div>
      </div>
      <div class="flex flex-wrap items-center gap-x-4 gap-y-2">
        {#each FLAGS as { flag, label } (flag)}
          <label class="flex items-center gap-1.5">
            <span class="text-muted-foreground">{label}</span>
            <NativeSelect size="sm" bind:value={h.form.flags[flag]} aria-label={label}>
              <option value="keep">Keep</option>
              <option value="on">On</option>
              <option value="off">Off</option>
              {#if flag === 'default' || flag === 'forced'}<option value="only">Only these</option>{/if}
            </NativeSelect>
          </label>
        {/each}
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <Tip
          text={h.form.flags.default === 'only' || h.form.flags.forced === 'only'
            ? '"Only these" also turns the flag off on each file\'s other tracks of the same type'
            : undefined}
        >
          <Button size="sm" disabled={busy || !ticked || !formSet} onclick={() => h.applyForm()}
            >Apply to {plural(ticked, 'track')}</Button
          >
        </Tip>
        <Button size="sm" variant="ghost" disabled={!formSet} onclick={() => h.resetForm()}>Reset</Button>
        <span class="mx-2 h-5 w-px bg-border" aria-hidden="true"></span>
        <label class="flex items-center gap-2">
          <span class="text-muted-foreground">Every file's title</span>
          <NativeSelect size="sm" bind:value={h.titleAction} aria-label="Every file's title">
            <option value="keep">Keep</option>
            <option value="file">From the file name</option>
            <option value="set">Set to</option>
            <option value="clear">Remove</option>
          </NativeSelect>
        </label>
        {#if h.titleAction === 'set'}
          <Input
            class="h-7 w-56 text-[0.8rem]"
            placeholder="Title"
            aria-label="Title for every file"
            bind:value={h.titleText}
          />
        {/if}
        <Button size="sm" variant="outline" disabled={busy || h.titleAction === 'keep'} onclick={() => h.applyTitles()}
          >Apply to {plural(h.files.length, 'file')}</Button
        >
      </div>
    </div>
  {/if}

  <div class="flex flex-wrap items-center gap-3 rounded-lg border bg-card p-3 text-sm">
    <span class="text-muted-foreground">
      {#if h.changeCount}
        {plural(h.changeCount, 'change')} staged in {plural(h.changedFiles.length, 'file')}. Nothing is written until
        Write.
      {:else}
        No changes staged.
      {/if}
    </span>
    <div class="ml-auto flex items-center gap-3">
      {#if h.writing}
        <div class="flex items-center gap-2 text-xs text-info tabular-nums">
          <div class="h-1.5 w-40 overflow-hidden rounded-full bg-muted">
            <div
              class="h-full rounded-full bg-info transition-[width]"
              style="width: {(h.writing.done / h.writing.total) * 100}%"
            ></div>
          </div>
          {percent(h.writing.done / h.writing.total)}
        </div>
      {:else}
        <Button variant="ghost" disabled={!h.changeCount} onclick={() => h.discard()}>Undo all</Button>
        <Button disabled={!h.changedFiles.length} onclick={() => h.write()}
          >Write {plural(h.changedFiles.length, 'file')}</Button
        >
      {/if}
    </div>
  </div>
</div>

{#if browsing}
  <FileBrowser
    title="Add MKVs"
    extensions={EXTENSIONS}
    onpick={(paths) => {
      browsing = false
      void h.add(paths)
    }}
    onclose={() => (browsing = false)}
  />
{/if}
