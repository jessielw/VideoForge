<script lang="ts">
  // Templates without a file: a job's whole run (video, crop, encoder, container, AutoQPF, audio, subtitles), set up
  // once and picked when adding jobs. Each rule set's own defaults are built in; star a template to
  // make it the rule set's default (New jobs starts on it). A job's Template menu saves one from a job.
  // A template's folder is part of its name ("Group / 1080p / Film"); the list shows them as a tree.
  import { toast } from 'svelte-sonner'
  import { onDestroy, tick } from 'svelte'
  import ArrowLeftIcon from '@lucide/svelte/icons/arrow-left'
  import ChevronRightIcon from '@lucide/svelte/icons/chevron-right'
  import CopyIcon from '@lucide/svelte/icons/copy'
  import FolderIcon from '@lucide/svelte/icons/folder'
  import PlusIcon from '@lucide/svelte/icons/plus'
  import SaveIcon from '@lucide/svelte/icons/save'
  import StarIcon from '@lucide/svelte/icons/star'
  import Trash2Icon from '@lucide/svelte/icons/trash-2'
  import ListChecksIcon from '@lucide/svelte/icons/list-checks'
  import { Button } from '$lib/components/ui/button'
  import ConfirmButton from '../components/ConfirmButton.svelte'
  import * as Card from '$lib/components/ui/card'
  import * as Dialog from '$lib/components/ui/dialog'
  import { Checkbox } from '$lib/components/ui/checkbox'
  import { Input } from '$lib/components/ui/input'
  import { NativeSelect } from '$lib/components/ui/native-select'
  import { Textarea } from '$lib/components/ui/textarea'
  import * as ToggleGroup from '$lib/components/ui/toggle-group'
  import EncoderPanel from '../components/EncoderPanel.svelte'
  import NameSettings from '../components/NameSettings.svelte'
  import FilterChain from '../components/FilterChain.svelte'
  import ResizeEditor from '../components/ResizeEditor.svelte'
  import TemplateAudioEditor from '../components/TemplateAudioEditor.svelte'
  import TemplateSubsEditor from '../components/TemplateSubsEditor.svelte'
  import TemplateTransfer from '../components/TemplateTransfer.svelte'
  import Tip from '../components/Tip.svelte'
  import { api } from '../lib/api'
  import { drafts } from '../lib/drafts'
  import { layout } from '../lib/layout.svelte'
  import { router } from '../lib/router.svelte'
  import { app } from '../lib/state.svelte'
  import { buildTree, joinName, SEP, splitName, type TreeNode } from '../lib/templateFolders'
  import { SOURCE_FILTERS, type CropMode, type FieldMode, type SourceFilter, type Template } from '../lib/types'

  type Choice = { name: string; data: Template; builtin: boolean }
  // What the editor holds: the saved template it started from (name null = not saved yet).
  type Open = { name: string | null; builtin: boolean; data: Template }

  const restored = drafts.read<{
    ruleSet: string
    opened: Open | null
    draft: Template | null
    draftName: string
    collapsed?: string[]
  }>('templates')
  let ruleSet = $state(restored?.ruleSet ?? '')
  let opened = $state<Open | null>(restored?.opened ?? null)
  let draft = $state<Template | null>(restored?.draft ?? null)
  // The name as two boxes: its folder (as typed, "a/b") and its own label; draftName is the stored form.
  let draftFolder = $state(splitName(restored?.draftName ?? '').folder.join(SEP))
  let draftLabel = $state(splitName(restored?.draftName ?? '').label)
  const draftName = $derived(joinName(draftFolder, draftLabel))
  function setName(name: string) {
    const { folder, label } = splitName(name)
    draftFolder = folder.join(SEP)
    draftLabel = label
  }
  let collapsed = $state<string[]>(restored?.collapsed ?? [])
  function toggleFolder(path: string) {
    collapsed = collapsed.includes(path) ? collapsed.filter((p) => p !== path) : [...collapsed, path]
  }
  let pending = $state<(() => void) | null>(null)
  let busy = $state(false)
  let error = $state('')

  const SIDES = ['left', 'top', 'right', 'bottom'] as const
  const CROP_MODES: { id: CropMode; label: string }[] = [
    { id: 'keep', label: "Keep each job's" },
    { id: 'fixed', label: 'Fixed' },
    { id: 'auto', label: 'Detect per job' },
  ]
  const FIELD_MODES: { id: FieldMode; label: string }[] = [
    { id: 'manual', label: 'As in the filters' },
    { id: 'auto', label: 'Scan per job' },
  ]

  const choices = $derived<Choice[]>(app.presetChoices('template', ruleSet))
  const tree = $derived(
    buildTree(
      choices.filter((c) => !c.builtin),
      (c) => c.name,
    ),
  )

  // Selecting several saved templates (a folder: all inside it) to delete at once.
  let selecting = $state(false)
  let picked = $state<string[]>([])
  let confirmDelete = $state(false)
  const leafNames = (n: TreeNode<Choice>): string[] =>
    n.kind === 'item' ? [n.item.name] : n.children.flatMap(leafNames)
  function pickMany(names: string[], on: boolean) {
    picked = on ? [...new Set([...picked, ...names])] : picked.filter((n) => !names.includes(n))
    confirmDelete = false
  }
  function stopSelecting() {
    selecting = false
    picked = []
    confirmDelete = false
  }
  async function deletePicked() {
    const names = [...picked]
    busy = true
    try {
      app.presets = await api.deletePresets('template', names)
      toast.success(`Deleted ${names.length} template${names.length === 1 ? '' : 's'}`)
      if (opened?.name && names.includes(opened.name)) opened = null // the effect opens the rule set's default
      stopSelecting()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    } finally {
      busy = false
    }
  }
  const starred = $derived(app.defaultTemplate(ruleSet))
  const ruleSetName = $derived(app.ruleSets.find((p) => p.id === ruleSet)?.name ?? ruleSet)
  const userNames = $derived(new Set(app.presets.template.map((t) => t.name)))
  const containers = $derived(app.ruleSets.find((p) => p.id === ruleSet)?.containers ?? [])
  const container = $derived(containers.find((c) => c.id === draft?.mux.container) ?? containers[0])
  // The container the extra arguments were typed for (mux.extra_container, which the server sets on a save), when
  // it isn't this one: warned, as on a job, until the arguments are edited.
  const typedFor = $derived.by(() => {
    const m = draft?.mux
    if (!m?.extra || m.extra_container == null || m.extra !== opened?.data.mux.extra) return null
    const was = containers.find((c) => c.id === m.extra_container) ?? containers[0]
    return was && container && was.id !== container.id ? was : null
  })
  // templates are shared; a rule set without a track editor ignores their audio and subtitles
  const trackEditor = $derived(app.ruleSets.find((p) => p.id === ruleSet)?.track_editor ?? false)
  const trackFlags = $derived(app.ruleSets.find((p) => p.id === ruleSet)?.track_properties ?? [])
  const audioFlags = $derived(trackFlags.filter((f) => f.kind === 'audio'))
  const subFlags = $derived(trackFlags.filter((f) => f.kind === 'sub'))
  const readOnly = $derived(!!opened?.builtin)
  const dirty = $derived(
    !!opened &&
      !!draft &&
      !opened.builtin &&
      (opened.name === null || draftName.trim() !== opened.name || canon(draft) !== canon(opened.data)),
  )

  function persist() {
    drafts.write('templates', $state.snapshot({ ruleSet, opened, draft, draftName, collapsed }))
  }
  function request(proceed: () => void) {
    if (busy) return
    if (dirty) pending = proceed
    else proceed()
  }
  $effect(() => {
    router.guard = request
    return () => {
      if (router.guard === request) router.guard = null
    }
  })
  onDestroy(persist)

  $effect(() => {
    if (!ruleSet && app.defaultRuleSet) ruleSet = app.defaultRuleSet.id
  })
  $effect(() => {
    // the first time the rule set's templates are known, open its default
    if (!opened && choices.length) open(choices.find((c) => c.name === starred) ?? choices[0])
  })

  function canon(v: unknown): string {
    return JSON.stringify(v, (_k, val) =>
      val && typeof val === 'object' && !Array.isArray(val)
        ? Object.fromEntries(Object.entries(val).sort(([a], [b]) => a.localeCompare(b)))
        : val,
    )
  }
  const copy = <T,>(v: T): T => structuredClone($state.snapshot(v)) as T

  function open(c: Choice) {
    opened = { name: c.builtin ? null : c.name, builtin: c.builtin, data: copy(c.data) }
    draft = copy(c.data)
    setName(c.name)
    pending = null
    error = ''
  }

  function pick(c: Choice) {
    request(() => {
      open(c)
      void showEditor()
    })
  }

  // Below 640 px the list and the editor take turns: opening a template shows the editor, All templates the list.
  let editing = $state(false)
  let nameField = $state<HTMLInputElement | null>(null)
  let backButton = $state<HTMLButtonElement | null>(null)
  let listEl = $state<HTMLUListElement | null>(null)
  async function showEditor() {
    editing = true
    if (!layout.small) return
    await tick()
    ;(readOnly ? backButton : nameField)?.focus()
  }
  async function toList() {
    editing = false
    await tick()
    // the open template's row, else the first name or folder (a row's star, aria-pressed, would change the default)
    const rows = listEl?.querySelectorAll<HTMLElement>('[aria-current="true"], button:not([aria-pressed])')
    ;([...(rows ?? [])].find((b) => b.getAttribute('aria-current')) ?? rows?.[0])?.focus()
  }
  function showList() {
    request(toList)
  }

  function unique(base: string): string {
    let name = base
    for (let i = 2; userNames.has(name); i++) name = `${base} ${i}`
    return name
  }

  function startNew() {
    const base = choices[0]?.data
    if (!base) return
    const folder = opened && !opened.builtin ? draftFolder : '' // in the open template's folder
    opened = { name: null, builtin: false, data: copy(base) }
    draft = copy(base)
    setName(unique(joinName(folder, 'New template')))
    error = ''
  }

  function duplicate() {
    if (!draft) return
    opened = { name: null, builtin: false, data: copy(draft) }
    setName(unique(`${draftName} copy`))
    error = ''
  }

  async function save(): Promise<boolean> {
    if (!opened || !draft) return false
    const name = draftName.trim()
    if (!draftLabel.trim()) {
      error = 'Give the template a name'
      return false
    }
    if (name !== opened.name && userNames.has(name)) {
      error = `There is already a template named ${name}`
      return false
    }
    busy = true
    if (draft.work_subfolder !== undefined) draft.work_subfolder = draft.work_subfolder.trim()
    const saved = copy(draft)
    try {
      if (opened.name && opened.name !== name) app.presets = await api.renamePreset('template', opened.name, name)
      app.presets = await api.savePreset('template', name, saved)
      // the server says what the extra arguments were typed for
      const typed = app.presets.template.find((t) => t.name === name)?.data.mux.extra_container
      saved.mux.extra_container = draft.mux.extra_container = typed
      opened = { name, builtin: false, data: saved }
      if (draftName === name) setName(name) // the folder as stored ("a / b")
      error = ''
      toast.success(`Saved ${name}`)
      return draftName.trim() === name && canon(draft) === canon(saved)
    } catch (e) {
      error = e instanceof Error ? e.message : String(e)
      return false
    } finally {
      busy = false
    }
  }

  async function remove() {
    if (!opened?.name) return
    const name = opened.name
    try {
      app.presets = await api.deletePreset('template', name)
      toast.success(`Deleted ${name}`)
      opened = null // the effect opens the rule set's default
      // below 640 px the Delete button that had focus is gone with the editor, so focus goes to the list
      if (layout.small) await toList()
      else editing = false
    } catch (e) {
      error = e instanceof Error ? e.message : String(e)
    }
  }

  async function star(c: Choice) {
    try {
      app.presets = await api.setTemplateDefault(ruleSet, c.builtin ? null : c.name)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    }
  }

  async function resolve(action: 'save' | 'discard' | 'stay') {
    const next = pending
    if (action === 'stay' || !next) {
      pending = null
      // below 640 px the edit may be out of sight (restored after a reload, or the window narrowed): show it
      if (action === 'stay' && !editing) void showEditor()
      return
    }
    if (action === 'save' && !(await save())) return
    if (action === 'discard' && opened) {
      if (opened.name === null) {
        opened = null
        draft = null
        setName('')
      } else {
        draft = copy(opened.data)
        setName(opened.name)
      }
    }
    pending = null
    next()
  }
</script>

<svelte:window
  onbeforeunload={(e) => {
    persist()
    if (dirty) {
      e.preventDefault()
      e.returnValue = ''
    }
  }}
/>

<div class="flex h-full">
  <section class="flex shrink-0 flex-col {layout.small ? (editing ? 'hidden' : 'w-full') : 'w-72 border-r'}">
    <div class="space-y-3 border-b p-4">
      <div class="flex items-center justify-between gap-2">
        <h1 tabindex="-1" class="text-xl font-semibold outline-none">Templates</h1>
        <Tip text="Select saved templates to delete several at once">
          <Button
            variant={selecting ? 'secondary' : 'ghost'}
            size="sm"
            disabled={!tree.length && !selecting}
            aria-pressed={selecting}
            onclick={() => (selecting ? stopSelecting() : (selecting = true))}><ListChecksIcon />Select</Button
          >
        </Tip>
      </div>
      <label class="flex items-center gap-2 text-sm text-muted-foreground">
        Rule set
        <NativeSelect
          class="min-w-0 flex-1"
          aria-label="Rule set"
          value={ruleSet}
          onchange={(e) => {
            const next = e.currentTarget.value
            request(() => {
              ruleSet = next
              opened = null
            })
          }}
        >
          {#each app.ruleSets as p (p.id)}<option value={p.id}>{p.name}</option>{/each}
        </NativeSelect>
      </label>
    </div>
    {#snippet row(c: Choice, label: string, depth: number)}
      {@const active = opened && (c.builtin ? opened.builtin && draftName === c.name : opened.name === c.name)}
      {@const chosen = picked.includes(c.name)}
      <li
        class="flex items-center gap-1 rounded-md {active && !selecting ? 'bg-primary/15' : 'hover:bg-accent'}"
        style:padding-left="{depth * 1.25}rem"
      >
        {#if selecting}
          <span class="flex size-8 shrink-0 items-center justify-center">
            {#if !c.builtin}<Checkbox
                checked={chosen}
                aria-label="Select {c.name}"
                onCheckedChange={(on) => pickMany([c.name], on)}
              />{/if}
          </span>
          <Tip class="flex min-w-0 flex-1" text={c.name}>
            <button
              class="min-w-0 flex-1 truncate py-1.5 pr-2 text-left text-sm {c.builtin ? 'text-muted-foreground' : ''}"
              disabled={c.builtin}
              onclick={() => pickMany([c.name], !chosen)}
            >
              {label}{#if c.builtin}<span class="ml-2 text-xs">built in</span>{/if}
            </button>
          </Tip>
        {:else}
          <Tip
            text={c.name === starred
              ? `This template is the default for new jobs with the ${ruleSetName} rule set`
              : `Make this template the default for new jobs with the ${ruleSetName} rule set`}
          >
            <Button
              variant="ghost"
              size="icon-sm"
              class={c.name === starred
                ? 'text-foreground hover:text-foreground'
                : 'text-muted-foreground opacity-50 hover:opacity-100'}
              aria-label="Default: {c.name}"
              aria-pressed={c.name === starred}
              onclick={() => star(c)}
            >
              <StarIcon class={c.name === starred ? 'fill-current' : ''} />
            </Button>
          </Tip>
          <Tip class="flex min-w-0 flex-1" text={c.name}>
            <button
              class="min-w-0 flex-1 truncate py-1.5 pr-2 text-left text-sm"
              aria-current={active ? 'true' : undefined}
              onclick={() => pick(c)}
            >
              {label}{#if c.builtin}<span class="ml-2 text-xs opacity-75">built in</span>{/if}
            </button>
          </Tip>
        {/if}
      </li>
    {/snippet}
    {#snippet nodes(list: TreeNode<Choice>[], depth: number)}
      {#each list as n (n.kind === 'folder' ? `folder:${n.path}` : `${n.item.builtin}:${n.item.name}`)}
        {#if n.kind === 'folder'}
          {@const open = !collapsed.includes(n.path)}
          {@const inside = leafNames(n)}
          {@const some = inside.filter((name) => picked.includes(name)).length}
          <li class="flex items-center gap-1" style:padding-left="{depth * 1.25}rem">
            {#if selecting}
              <span class="flex size-8 shrink-0 items-center justify-center">
                <Checkbox
                  checked={some === inside.length}
                  indeterminate={some > 0 && some < inside.length}
                  aria-label="Select everything in {n.name}"
                  onCheckedChange={(on) => pickMany(inside, on)}
                />
              </span>
            {/if}
            <button
              class="flex w-full items-center gap-1.5 rounded-md py-1.5 pr-2 pl-1.5 text-left text-sm text-muted-foreground hover:bg-accent hover:text-foreground"
              aria-expanded={open}
              onclick={() => toggleFolder(n.path)}
            >
              <ChevronRightIcon class="size-4 shrink-0 transition-transform {open ? 'rotate-90' : ''}" />
              <FolderIcon class="size-4 shrink-0" />
              <span class="min-w-0 flex-1 truncate font-medium">{n.name}</span>
              <span class="text-xs tabular-nums">{n.count}</span>
            </button>
          </li>
          {#if open}{@render nodes(n.children, depth + 1)}{/if}
        {:else}
          {@render row(n.item, n.label, depth)}
        {/if}
      {/each}
    {/snippet}
    <ul bind:this={listEl} class="min-h-0 flex-1 overflow-auto p-2" aria-label="Templates">
      {#each choices.filter((c) => c.builtin) as c (`${c.builtin}:${c.name}`)}{@render row(c, c.name, 0)}{/each}
      {@render nodes(tree, 0)}
    </ul>
    <div class="space-y-2 border-t p-2">
      {#if selecting}
        {#if confirmDelete}
          <p class="px-1 text-sm" role="alert">
            Delete {picked.length} template{picked.length === 1 ? '' : 's'}? This can't be undone.
          </p>
          <div class="grid grid-cols-2 gap-2">
            <Button variant="destructive" disabled={busy} onclick={deletePicked}><Trash2Icon />Delete</Button>
            <Button variant="outline" disabled={busy} onclick={() => (confirmDelete = false)}>Keep them</Button>
          </div>
        {:else}
          <p class="px-1 text-sm text-muted-foreground" aria-live="polite">{picked.length} selected</p>
          <div class="grid grid-cols-2 gap-2">
            <Button variant="destructive" disabled={busy || !picked.length} onclick={() => (confirmDelete = true)}>
              <Trash2Icon />Delete{picked.length ? ` ${picked.length}` : ''}
            </Button>
            <Button variant="outline" disabled={busy} onclick={stopSelecting}>Done</Button>
          </div>
        {/if}
      {:else}
        <Button
          variant="outline"
          class="w-full"
          onclick={() =>
            request(() => {
              startNew()
              void showEditor()
            })}><PlusIcon />New template</Button
        >
        <TemplateTransfer current={draft ? { name: draftName.trim(), data: draft } : null} disabled={busy} />
      {/if}
    </div>
  </section>

  <section class="@container/template-editor min-w-0 flex-1 overflow-auto {layout.small && !editing ? 'hidden' : ''}">
    {#if draft && opened}
      <div class="space-y-4 p-4 sm:p-6">
        {#if layout.small}
          <Button bind:ref={backButton} variant="ghost" size="sm" class="-ml-2" onclick={showList}
            ><ArrowLeftIcon />All templates</Button
          >
        {/if}
        <header class="flex flex-wrap items-center gap-2">
          {#if !readOnly}
            <Tip text="The template's folder. Use / for a folder inside a folder, as in Group / 1080p.">
              <Input class="w-44" aria-label="Template folder" placeholder="No folder" bind:value={draftFolder} />
            </Tip>
            <span class="text-muted-foreground" aria-hidden="true">/</span>
          {/if}
          <Input
            bind:ref={nameField}
            class="max-w-sm text-base font-semibold"
            aria-label="Template name"
            bind:value={draftLabel}
            disabled={readOnly}
          />
          {#if dirty}<span class="text-xs text-warning"
              >{opened.name === null ? 'Not saved yet' : 'Unsaved changes'}</span
            >{/if}
          <div class="ml-auto flex flex-wrap gap-2">
            {#if !readOnly}<Button onclick={save} disabled={busy || !dirty}><SaveIcon />Save</Button>{/if}
            <Button variant="outline" onclick={duplicate}
              ><CopyIcon />{readOnly ? 'Duplicate to change it' : 'Duplicate'}</Button
            >
            {#if opened.name}
              {#key opened.name}
                <ConfirmButton class="hover:text-destructive" onconfirm={remove}><Trash2Icon />Delete</ConfirmButton>
              {/key}
            {/if}
          </div>
        </header>
        {#if readOnly}<p class="text-sm text-muted-foreground">
            The rule set's own settings for a new job. Duplicate it to make your own.
          </p>{/if}
        {#if error}<p class="text-sm text-destructive">{error}</p>{/if}

        <fieldset
          disabled={readOnly}
          class="grid min-w-0 grid-cols-[minmax(0,1fr)] gap-4 @min-[56rem]/template-editor:grid-cols-2"
        >
          <Card.Root class="@container/video gap-4 p-4">
            <span class="section-label">Video</span>
            <label
              class="grid grid-cols-[minmax(0,1fr)] items-baseline gap-2 text-sm @min-[24rem]/video:grid-cols-[7rem_minmax(0,1fr)]"
            >
              <span class="text-muted-foreground">Source filter</span>
              <NativeSelect
                class="w-full"
                value={draft.video.source_filter}
                onchange={(e) => (draft!.video.source_filter = e.currentTarget.value as SourceFilter)}
              >
                {#each SOURCE_FILTERS as f (f.id)}<option value={f.id} title={f.title}>{f.label}</option>{/each}
              </NativeSelect>
            </label>
            <div
              class="grid grid-cols-[minmax(0,1fr)] items-baseline gap-2 text-sm @min-[24rem]/video:grid-cols-[7rem_minmax(0,1fr)]"
            >
              <span class="hidden @min-[24rem]/video:block"></span>
              <label class="flex items-center gap-2">
                <Checkbox
                  checked={draft.video.pulldown}
                  disabled={readOnly || (draft.video.source_filter === 'ffms2' && !draft.video.pulldown)}
                  onCheckedChange={(v) => (draft!.video.pulldown = v)}
                />
                Apply pulldown (soft telecine; BestSource or L-SMASH Works)
              </label>
            </div>
            <div
              class="grid grid-cols-[minmax(0,1fr)] items-baseline gap-2 text-sm @min-[24rem]/video:grid-cols-[7rem_minmax(0,1fr)]"
              data-filter-section="crop"
            >
              <span class="text-muted-foreground">Crop</span>
              <div class="min-w-0 space-y-2">
                <ToggleGroup.Root
                  type="single"
                  variant="outline"
                  spacing={1}
                  class="w-fit max-w-full flex-wrap"
                  disabled={readOnly}
                  value={draft.crop_mode}
                  onValueChange={(v) => v && (draft!.crop_mode = v as CropMode)}
                >
                  {#each CROP_MODES as m (m.id)}
                    <ToggleGroup.Item
                      value={m.id}
                      class="px-3 data-[state=on]:border-primary data-[state=on]:bg-primary/15 data-[state=on]:text-foreground"
                      >{m.label}</ToggleGroup.Item
                    >
                  {/each}
                </ToggleGroup.Root>
                {#if draft.crop_mode === 'fixed'}
                  <div class="grid grid-cols-[auto_minmax(0,1fr)_auto_minmax(0,1fr)] items-center gap-2 text-sm">
                    {#each SIDES as side (side)}
                      <label class="text-muted-foreground capitalize" for="tcrop-{side}">{side}</label>
                      <Input id="tcrop-{side}" type="number" step="2" min="0" bind:value={draft.video.crop[side]} />
                    {/each}
                  </div>
                  <p class="text-xs text-muted-foreground">
                    Uses the same crop on every job, for sources that share their black bars, such as one show.
                  </p>
                {:else if draft.crop_mode === 'auto'}
                  <p class="text-xs text-muted-foreground">
                    Detects each job's crop after it's added. The source is indexed first, which takes a while the first
                    time.
                  </p>
                {:else}
                  <p class="text-xs text-muted-foreground">Applying the template leaves each job's crop as it is.</p>
                {/if}
              </div>
            </div>
            <div
              class="grid grid-cols-[minmax(0,1fr)] items-baseline gap-2 text-sm @min-[24rem]/video:grid-cols-[7rem_minmax(0,1fr)]"
            >
              <span class="text-muted-foreground">Field</span>
              <div class="min-w-0 space-y-2">
                <ToggleGroup.Root
                  type="single"
                  variant="outline"
                  spacing={1}
                  class="w-fit max-w-full flex-wrap"
                  disabled={readOnly}
                  value={draft.field_mode ?? 'manual'}
                  onValueChange={(v) => v && (draft!.field_mode = v as FieldMode)}
                >
                  {#each FIELD_MODES as m (m.id)}
                    <ToggleGroup.Item
                      value={m.id}
                      class="px-3 data-[state=on]:border-primary data-[state=on]:bg-primary/15 data-[state=on]:text-foreground"
                      >{m.label}</ToggleGroup.Item
                    >
                  {/each}
                </ToggleGroup.Root>
                {#if draft.field_mode === 'auto'}
                  <p class="text-xs text-muted-foreground">
                    Each interlaced or pulldown-flagged source gets a field scan after its index, and its result is the
                    job's Field step (IVTC, a deinterlacer, or none), with Apply pulldown where the scan needs it. Field
                    steps in the filters below are left out. Progressive sources get none and aren't scanned.
                  </p>
                {:else}
                  <p class="text-xs text-muted-foreground">
                    Every job gets the Field steps in the filters below, if any.
                  </p>
                {/if}
              </div>
            </div>
            <ResizeEditor bind:resize={draft.video.resize} disabled={readOnly} />
            <FilterChain
              bind:filters={draft.video.filters}
              crop={draft.crop_mode === 'fixed' ? draft.video.crop : undefined}
              resize={draft.video.resize}
              template
              disabled={readOnly || draft.video.custom !== null}
            />
            <div class="space-y-2">
              <label class="flex items-center gap-2 text-sm">
                <Checkbox
                  checked={draft.video.custom !== null}
                  disabled={readOnly}
                  onCheckedChange={(on) => (draft!.video.custom = on ? (opened?.data.video.custom ?? '') : null)}
                />
                Custom script body (instead of the filters)
              </label>
              {#if draft.video.custom !== null}
                <Textarea
                  class="h-40 w-full font-mono text-xs"
                  aria-label="Custom script body"
                  placeholder={'clip = src  # reads `src`, leaves the result in `clip`'}
                  bind:value={draft.video.custom}
                />
              {/if}
            </div>
          </Card.Root>

          <div class="min-w-0 space-y-4">
            <Card.Root class="@container/output gap-3 p-4">
              <span class="section-label">Output</span>
              <div
                class="grid grid-cols-[minmax(0,1fr)] items-baseline gap-3 text-sm @min-[26rem]/output:grid-cols-[7rem_minmax(0,1fr)]"
              >
                <span class="text-muted-foreground">Container</span>
                {#if containers.length > 1}
                  <ToggleGroup.Root
                    type="single"
                    variant="outline"
                    spacing={1}
                    class="w-fit max-w-full flex-wrap"
                    disabled={readOnly}
                    value={containers.some((c) => c.id === draft?.mux.container)
                      ? draft.mux.container
                      : containers[0].id}
                    onValueChange={(v) => v && (draft!.mux.container = v)}
                  >
                    {#each containers as c (c.id)}
                      <ToggleGroup.Item
                        value={c.id}
                        class="px-4 data-[state=on]:border-primary data-[state=on]:bg-primary/15 data-[state=on]:text-foreground"
                        >{c.label}</ToggleGroup.Item
                      >
                    {/each}
                  </ToggleGroup.Root>
                {:else}
                  <span
                    >{containers[0]?.label ?? '—'}{draft.mux.container && draft.mux.container !== containers[0]?.id
                      ? ` (this rule set can't make ${draft.mux.container.toUpperCase()})`
                      : ''}</span
                  >
                {/if}
                {#if container?.id === 'mkv'}
                  <!-- self-start: the row starts with a checkbox, whose baseline moves with its tick; its first line is at the top -->
                  <span class="self-start text-muted-foreground">PGS compression</span>
                  <label class="flex items-center gap-2">
                    <Checkbox
                      checked={draft.mux.pgs_zlib ?? false}
                      disabled={readOnly}
                      onCheckedChange={(v) => (draft!.mux.pgs_zlib = v)}
                    />
                    Compress PGS subtitles with zlib
                  </label>
                {/if}
                <span class="text-muted-foreground">Extra arguments</span>
                <Input
                  class="font-mono text-xs placeholder:font-sans"
                  aria-label="Extra arguments for {container?.tool ?? 'the output'}"
                  placeholder="added to the {container?.tool ?? 'output'} command as typed"
                  bind:value={draft.mux.extra}
                />
                {#if typedFor}
                  <p class="text-xs text-warning @min-[26rem]/output:col-start-2">
                    These were typed for {typedFor.label}, but the container is now {container?.label}. Change or clear
                    them.
                  </p>
                {/if}
                <NameSettings
                  mux={draft.mux}
                  mkv={container?.id === 'mkv'}
                  disabled={readOnly}
                  policy={app.ruleSets.find((r) => r.id === ruleSet)?.naming}
                  ruleSetName={app.ruleSets.find((r) => r.id === ruleSet)?.name}
                  onchange={(mux) => (draft!.mux = mux)}
                />
                <label for="template-work-subfolder" class="text-muted-foreground">Work subfolder</label>
                <div class="space-y-1.5">
                  <Input
                    id="template-work-subfolder"
                    name="work_subfolder"
                    aria-describedby="template-work-subfolder-help"
                    maxlength={80}
                    spellcheck={false}
                    disabled={readOnly}
                    bind:value={draft.work_subfolder}
                  />
                  <p id="template-work-subfolder-help" class="text-xs text-muted-foreground">
                    One optional folder name under the active profile for new jobs using the global work folder.
                  </p>
                </div>
                <span class="hidden @min-[26rem]/output:block"></span>
                <label class="flex items-center gap-2">
                  <Checkbox checked={draft.qpf} disabled={readOnly} onCheckedChange={(v) => (draft!.qpf = v)} />
                  AutoQPF: chapters from the source (or every 5%) and keyframes on them
                </label>
              </div>
            </Card.Root>
            <Card.Root class="p-4">
              <EncoderPanel
                {ruleSet}
                value={draft.encoder}
                disabled={readOnly}
                onchange={(v) => (draft!.encoder = v)}
              />
            </Card.Root>
          </div>
        </fieldset>
        <Card.Root class="gap-3 p-4">
          <span class="section-label">Audio</span>
          {#if !trackEditor}
            <p class="text-xs text-muted-foreground">
              {ruleSetName} picks its jobs' audio by its own rules, so these settings apply only to jobs with other rule sets.
            </p>
          {/if}
          <TemplateAudioEditor
            value={draft.audio ?? null}
            flags={audioFlags}
            disabled={readOnly}
            onchange={(v) => (draft!.audio = v)}
          />
        </Card.Root>
        <Card.Root class="gap-3 p-4">
          <span class="section-label">Subtitles</span>
          {#if !trackEditor}
            <p class="text-xs text-muted-foreground">
              {ruleSetName} picks its jobs' subtitles by its own rules, so these settings apply only to jobs with other rule
              sets.
            </p>
          {/if}
          <TemplateSubsEditor
            value={draft.subs ?? null}
            flags={subFlags}
            disabled={readOnly}
            onchange={(v) => (draft!.subs = v)}
          />
        </Card.Root>
      </div>
    {:else}
      <div class="flex h-full items-center justify-center text-muted-foreground">Loading…</div>
    {/if}
  </section>
</div>

<Dialog.Root
  open={pending !== null}
  onOpenChange={(open) => {
    if (!open && !busy) pending = null
  }}
>
  <Dialog.Content>
    <Dialog.Header>
      <Dialog.Title>Save changes to {draftName}?</Dialog.Title>
      <Dialog.Description>Save this template before continuing, discard the edits, or stay here.</Dialog.Description>
    </Dialog.Header>
    {#if error}<p role="alert" class="text-sm text-destructive">{error}</p>{/if}
    <Dialog.Footer>
      <Button variant="ghost" disabled={busy} onclick={() => resolve('stay')}>Stay</Button>
      <Button variant="outline" disabled={busy} onclick={() => resolve('discard')}>Discard</Button>
      <Button disabled={busy} onclick={() => resolve('save')}>Save</Button>
    </Dialog.Footer>
  </Dialog.Content>
</Dialog.Root>
