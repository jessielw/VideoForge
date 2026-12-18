<script lang="ts">
  // Settings › Presets: the user's own audio encoders, written as command templates with %macros%
  // (core.custom_audio). Edited one at a time in a draft; Save sends the whole list.
  import PlusIcon from '@lucide/svelte/icons/plus'
  import XIcon from '@lucide/svelte/icons/x'
  import { Button } from '$lib/components/ui/button'
  import { Checkbox } from '$lib/components/ui/checkbox'
  import { Input } from '$lib/components/ui/input'
  import { NativeSelect } from '$lib/components/ui/native-select'
  import { Textarea } from '$lib/components/ui/textarea'
  import { api } from '../lib/api'
  import type { AudioMacro, CustomAudioEncoder } from '../lib/types'

  let {
    encoders,
    problems,
    macros,
    tools,
    allowCommands,
    disabled = false,
    save,
  }: {
    encoders: CustomAudioEncoder[]
    problems: Record<string, string[]>
    macros: AudioMacro[]
    tools: string[]
    allowCommands: boolean
    disabled?: boolean
    save: (encoders: CustomAudioEncoder[]) => Promise<boolean>
  } = $props()

  const CODECS = ['flac', 'aac', 'opus', 'ac3', 'eac3', 'mp3', 'vorbis', 'lpcm']
  const LAYOUTS = ['1.0', '2.0', '5.0', '5.1', '6.1', '7.1']
  const EXAMPLE = '%ffmpeg% -i %source% -map 0:a:%track% %filters% -c:a flac -sample_fmt s32 %output%'

  let editing = $state<number | null>(null) // its index, or encoders.length for a new one
  let draft = $state<CustomAudioEncoder | null>(null)
  let preview = $state<{ problems: string[]; commands: string[] }>({ problems: [], commands: [] })
  let busy = $state(false)

  function blank(): CustomAudioEncoder {
    return {
      id: '',
      label: '',
      codec: 'flac',
      suffix: '.flac',
      commands: [EXAMPLE],
      layouts: [...LAYOUTS],
      bitrate: null,
      bitrate_min: 8,
      bitrate_max: 2048,
      options: [],
      normalize: true,
      filter: '',
    }
  }

  // an id from the name, for a new encoder: "FLAC 24-bit" -> "flac-24-bit"
  const slug = (label: string) =>
    label
      .toLowerCase()
      .replace(/[^a-z0-9_-]+/g, '-')
      .replace(/^-+|-+$/g, '')
      .slice(0, 48)

  function open(i: number) {
    editing = i
    draft = structuredClone($state.snapshot(i < encoders.length ? encoders[i] : blank()))
  }

  function close() {
    editing = draft = null
  }

  async function commit() {
    if (!draft || editing === null) return
    if (editing === encoders.length && !draft.id) draft.id = slug(draft.label)
    const list = $state.snapshot(encoders).slice()
    list[editing] = $state.snapshot(draft)
    busy = true
    if (await save(list)) close()
    busy = false
  }

  async function remove(i: number) {
    busy = true
    await save($state.snapshot(encoders).filter((_, j) => j !== i))
    busy = false
  }

  // the commands for a sample 7.1 track, as the draft stands (a moment after the last change)
  let previewTimer: ReturnType<typeof setTimeout> | undefined
  $effect(() => {
    if (!draft) return
    const snapshot = $state.snapshot(draft)
    if (!snapshot.id) snapshot.id = slug(snapshot.label) || 'new'
    clearTimeout(previewTimer)
    previewTimer = setTimeout(() => {
      api
        .previewCustomAudio(snapshot)
        .then((p) => (preview = p))
        .catch((e) => (preview = { problems: [e instanceof Error ? e.message : String(e)], commands: [] }))
    }, 300)
    return () => clearTimeout(previewTimer)
  })

  function toggleLayout(layout: string, on: boolean) {
    if (!draft) return
    draft.layouts = LAYOUTS.filter((l) => (l === layout ? on : draft!.layouts.includes(l)))
  }
</script>

<section class="col-span-full min-w-0 space-y-3" aria-labelledby="custom-audio-heading">
  <div class="flex flex-wrap items-center gap-x-3 gap-y-1">
    <h2 id="custom-audio-heading" class="font-medium">Custom audio encoders</h2>
    <span class="min-w-48 flex-1 text-xs text-muted-foreground">
      Your own audio encodes, written as commands with macros. They're offered beside the built-in encoders in every
      job, template and audio preset.
    </span>
    <Button variant="ghost" href="#/macros" target="_blank" rel="noopener">All macros ↗</Button>
    {#if editing === null}
      <Button variant="outline" {disabled} onclick={() => open(encoders.length)}><PlusIcon />Add encoder</Button>
    {/if}
  </div>

  {#if encoders.length && editing === null}
    <div class="divide-y divide-border/60 rounded-xl border bg-card">
      {#each encoders as e, i (e.id)}
        <div class="flex min-w-0 flex-wrap items-center gap-2 px-4 py-3">
          <div class="min-w-0 flex-1">
            <div class="text-sm">
              {e.label} <span class="text-xs text-muted-foreground">· {e.codec} {e.suffix}</span>
            </div>
            <code class="block truncate text-xs text-muted-foreground">{e.commands.join(' | ')}</code>
            {#each problems[e.id] ?? [] as p (p)}
              <p class="text-xs text-destructive">Not offered: {p}</p>
            {/each}
          </div>
          <Button variant="outline" disabled={disabled || busy} onclick={() => open(i)}>Edit</Button>
          <Button
            variant="ghost"
            size="icon"
            aria-label="Delete {e.label}"
            disabled={disabled || busy}
            onclick={() => remove(i)}><XIcon /></Button
          >
        </div>
      {/each}
    </div>
  {/if}

  {#if draft}
    <div class="space-y-4 rounded-xl border bg-card px-4 py-3">
      <div class="flex flex-wrap items-end gap-3">
        <label class="grid min-w-48 flex-1 gap-1 text-xs text-muted-foreground"
          >Name
          <Input class="text-sm" bind:value={draft.label} placeholder="FLAC 24-bit" />
        </label>
        <label class="grid gap-1 text-xs text-muted-foreground"
          >Id
          <Input
            class="w-40 font-mono text-xs"
            value={draft.id || slug(draft.label)}
            disabled={editing !== encoders.length}
            onchange={(e) => (draft!.id = e.currentTarget.value.trim())}
          />
        </label>
        <label class="grid gap-1 text-xs text-muted-foreground"
          >Makes
          <NativeSelect bind:value={draft.codec}>
            {#each CODECS as c (c)}<option value={c}>{c}</option>{/each}
          </NativeSelect>
        </label>
        <label class="grid gap-1 text-xs text-muted-foreground"
          >File extension
          <Input class="w-24 font-mono text-xs" bind:value={draft.suffix} />
        </label>
      </div>
      {#if editing !== encoders.length}
        <p class="text-xs text-muted-foreground">
          The id can't change: jobs, templates and presets name the encoder by it.
        </p>
      {/if}

      <div class="space-y-1">
        <span class="text-xs text-muted-foreground">Channel layouts it makes</span>
        <div class="flex flex-wrap gap-x-4 gap-y-1.5">
          {#each LAYOUTS as l (l)}
            <label class="flex items-center gap-1.5 text-xs">
              <Checkbox checked={draft.layouts.includes(l)} onCheckedChange={(v) => toggleLayout(l, v)} />{l}
            </label>
          {/each}
        </div>
      </div>

      <div class="flex flex-wrap items-end gap-3">
        <label class="flex items-center gap-1.5 text-xs">
          <Checkbox checked={draft.bitrate !== null} onCheckedChange={(v) => (draft!.bitrate = v ? 256 : null)} />Takes
          a bitrate (%bitrate%)
        </label>
        {#if draft.bitrate !== null}
          <label class="grid gap-1 text-xs text-muted-foreground"
            >Default kb/s<Input type="number" class="w-24" bind:value={draft.bitrate} /></label
          >
          <label class="grid gap-1 text-xs text-muted-foreground"
            >Lowest<Input type="number" class="w-24" bind:value={draft.bitrate_min} /></label
          >
          <label class="grid gap-1 text-xs text-muted-foreground"
            >Highest<Input type="number" class="w-24" bind:value={draft.bitrate_max} /></label
          >
        {/if}
        <label class="flex items-center gap-1.5 text-xs">
          <Checkbox bind:checked={draft.normalize} />Offers Normalize (applied in %filters%)
        </label>
      </div>

      <label class="grid gap-1 text-xs text-muted-foreground"
        >Filter (optional): an ffmpeg filter added last to %filters%, e.g. a dither to 16-bit
        <Input
          class="font-mono text-xs"
          bind:value={draft.filter}
          placeholder="aresample=osf=s16:dither_method=improved_e_weighted"
          spellcheck="false"
        />
      </label>

      <div class="space-y-2">
        <span class="text-xs text-muted-foreground">
          {draft.commands.length > 1 ? 'Commands (the first is piped into the second)' : 'Command'}
        </span>
        {#each draft.commands as _, i (i)}
          <div class="flex items-start gap-2">
            <Textarea class="min-h-16 flex-1 font-mono text-xs" bind:value={draft.commands[i]} spellcheck="false" />
            {#if draft.commands.length > 1}
              <Button
                variant="ghost"
                size="icon"
                aria-label="Remove command {i + 1}"
                onclick={() => draft!.commands.splice(i, 1)}><XIcon /></Button
              >
            {/if}
          </div>
        {/each}
        {#if draft.commands.length < 2}
          <Button variant="outline" size="sm" onclick={() => draft!.commands.push('%qaac% --tvbr 127 -o %output% -')}
            ><PlusIcon />Pipe into a second command</Button
          >
        {/if}
        <p class="text-xs text-muted-foreground">
          Each command starts with a tool ({tools.join(', ')}) or a program in %tools_dir%{allowCommands
            ? ', or any program (videoforge.toml allows commands)'
            : '. Another program needs [actions] commands = true in videoforge.toml'}. Quote a word with spaces in
          double quotes; %% is a literal %. The mux applies the source's delay.
        </p>
      </div>

      <div class="space-y-2">
        <span class="text-xs text-muted-foreground">Options (shown in each track's Settings, used as %opt:key%)</span>
        {#each draft.options as o, i (i)}
          <div class="flex flex-wrap items-center gap-2">
            <Input class="w-28 font-mono text-xs" placeholder="key" bind:value={o.key} aria-label="Option key" />
            <Input class="w-36 text-sm" placeholder="Name" bind:value={o.label} aria-label="Option name" />
            <Input class="w-24 text-sm" placeholder="Default" bind:value={o.default} aria-label="Default" />
            <Input
              class="min-w-32 flex-1 text-sm"
              placeholder="Choices, comma-separated (empty: any text)"
              value={o.choices.join(', ')}
              aria-label="Choices"
              onchange={(e) =>
                (o.choices = e.currentTarget.value
                  .split(',')
                  .map((c) => c.trim())
                  .filter(Boolean))}
            />
            <Button variant="ghost" size="icon" aria-label="Remove option" onclick={() => draft!.options.splice(i, 1)}
              ><XIcon /></Button
            >
          </div>
        {/each}
        <Button
          variant="outline"
          size="sm"
          onclick={() => draft!.options.push({ key: '', label: '', default: '', choices: [], help: '' })}
          ><PlusIcon />Add option</Button
        >
      </div>

      <details class="text-xs">
        <summary class="cursor-pointer text-muted-foreground"
          >Macros <a
            class="ml-2 underline underline-offset-2 hover:text-foreground"
            href="#/macros"
            target="_blank"
            rel="noopener">Open the full list in a new tab ↗</a
          ></summary
        >
        <dl class="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
          {#each macros as m (m.token)}
            <dt class="font-mono">{m.token}</dt>
            <dd class="text-muted-foreground">{m.help}{m.list ? ' (a whole word of its own)' : ''}</dd>
          {/each}
        </dl>
      </details>

      <div class="space-y-1 rounded-lg border bg-muted/50 p-2">
        <div class="text-xs font-medium">For a 7.1 TrueHD track</div>
        {#each preview.commands as c, i (i)}
          <code class="block text-xs break-all text-muted-foreground">{c}</code>
        {/each}
        {#each preview.problems as p (p)}
          <p class="text-xs text-destructive">{p}</p>
        {/each}
      </div>

      <div class="flex gap-2">
        <Button disabled={disabled || busy || preview.problems.length > 0} onclick={commit}>Save</Button>
        <Button variant="outline" disabled={busy} onclick={close}>Cancel</Button>
      </div>
    </div>
  {/if}
</section>
