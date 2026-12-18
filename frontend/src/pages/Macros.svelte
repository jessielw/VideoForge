<script lang="ts">
  import { toast } from 'svelte-sonner'
  import { copyText } from '../lib/clipboard'
  // Every macro a custom audio encoder's command can use (core/execute/audio.py's AUDIO_MACROS), with its value
  // where it's the same for every job. Opened in a tab of its own beside Settings › Presets.
  import CheckIcon from '@lucide/svelte/icons/check'
  import CopyIcon from '@lucide/svelte/icons/copy'
  import { Button } from '$lib/components/ui/button'
  import { Input } from '$lib/components/ui/input'
  import { api } from '../lib/api'
  import type { AudioMacro } from '../lib/types'
  import Tip from '../components/Tip.svelte'

  let macros = $state<AudioMacro[]>([])
  let tools = $state<string[]>([])
  let error = $state('')
  let query = $state('')
  let copied = $state('')

  $effect(() => {
    api
      .config()
      .then((c) => {
        macros = c.audio_macros
        tools = c.custom_audio_tools
      })
      .catch((e) => (error = e instanceof Error ? e.message : String(e)))
  })

  const shown = $derived.by(() => {
    const q = query.trim().toLowerCase()
    return q ? macros.filter((m) => `${m.token} ${m.help} ${m.value ?? ''}`.toLowerCase().includes(q)) : macros
  })

  async function copy(text: string) {
    try {
      await copyText(text)
    } catch {
      toast.error(`Couldn't copy: select ${text} and copy it yourself`)
      return
    }
    copied = text
    setTimeout(() => copied === text && (copied = ''), 1500)
  }
</script>

<div class="h-full overflow-y-auto p-6 max-sm:p-3">
  <div class="mx-auto max-w-5xl space-y-4">
    <header class="space-y-1">
      <h1 class="text-xl font-semibold">Command macros</h1>
      <p class="text-sm text-muted-foreground">
        What a custom audio encoder's command can use (Settings → Presets → Custom audio encoders). Each is filled in
        for the track being encoded when the job runs.
      </p>
    </header>

    <ul class="list-disc space-y-1 pl-5 text-sm text-muted-foreground">
      <li>
        A command starts with a tool ({tools.join(', ')}) or a program in <code>%tools_dir%</code>, such as
        <code>%tools_dir%\sox\sox.exe</code>. Any other program needs <code>[actions] commands = true</code> in videoforge.toml.
      </li>
      <li>
        Words are split at spaces; double quotes keep one with spaces together. A macro's value is always one word, even
        a path with spaces.
      </li>
      <li><code>%%</code> is a literal <code>%</code>.</li>
      <li>A list macro must be a word of its own: it becomes several words, or none.</li>
      <li>A command must write <code>%output%</code>.</li>
    </ul>

    <Input class="max-w-sm" placeholder="Search macros" bind:value={query} aria-label="Search macros" />

    {#if error}
      <p class="text-sm text-destructive">{error}</p>
    {/if}

    <div class="overflow-x-auto rounded-xl border bg-card">
      <table class="w-full text-sm">
        <thead class="text-left text-xs text-muted-foreground">
          <tr class="border-b">
            <th class="w-0 pl-2"><span class="sr-only">Copy</span></th>
            <th class="py-2 pr-4 pl-1 font-medium">Macro</th>
            <th class="px-4 py-2 font-medium">What it holds</th>
            <th class="px-4 py-2 font-medium">Here</th>
          </tr>
        </thead>
        <tbody>
          {#each shown as m (m.token)}
            <tr class="border-b border-border/60 last:border-0">
              <!-- the copy icon in a column of its own, so the icons line up whatever the token's width -->
              <td class="w-0 py-1.5 pr-0 pl-2 align-top">
                <Tip text={copied === m.token ? 'Copied' : 'Copy'}>
                  <Button
                    variant="ghost"
                    size="icon"
                    class="size-7 text-muted-foreground"
                    aria-label="Copy {m.token}"
                    onclick={() => copy(m.token)}
                  >
                    {#if copied === m.token}<CheckIcon class="text-success" />{:else}<CopyIcon />{/if}
                  </Button>
                </Tip>
              </td>
              <td class="py-2 pr-4 pl-1 align-top whitespace-nowrap">
                <button
                  type="button"
                  class="cursor-copy rounded font-mono text-xs hover:text-primary"
                  title="Click to copy"
                  onclick={() => copy(m.token)}>{m.token}</button
                >
              </td>
              <td class="px-4 py-2 align-top">
                {m.help}{#if m.list}<span class="text-muted-foreground"> (a list macro)</span>{/if}
              </td>
              <td class="px-4 py-2 align-top">
                {#if m.value}
                  <code class="font-mono text-xs break-all text-muted-foreground">{m.value}</code>
                {:else}
                  <span class="text-xs text-muted-foreground">Per job</span>
                {/if}
              </td>
            </tr>
          {:else}
            <tr><td colspan="4" class="px-4 py-3 text-sm text-muted-foreground">No macro matches.</td></tr>
          {/each}
        </tbody>
      </table>
    </div>
  </div>
</div>
