<script lang="ts">
  // The commands a job runs, and the user's own edits of them (core/pipeline/edits.py): an edit holds until the
  // job's settings change that step's command, so it's the last thing to do before a run.
  import PencilIcon from '@lucide/svelte/icons/pencil'
  import Tip from './Tip.svelte'
  import LockIcon from '@lucide/svelte/icons/lock'
  import { toast } from 'svelte-sonner'
  import { Badge } from '$lib/components/ui/badge'
  import { Button } from '$lib/components/ui/button'
  import { Textarea } from '$lib/components/ui/textarea'
  import { api } from '../lib/api'
  import type { CommandStep } from '../lib/types'

  let {
    jobId,
    commands,
    editable,
    editsReset,
    onchanged,
  }: {
    jobId: string
    commands: CommandStep[]
    editable: boolean // the job isn't queued or running
    editsReset: string[] // steps whose edit the job's settings dropped
    onchanged: () => void
  } = $props()

  let editing = $state<string | null>(null)
  let lines = $state<string[]>([])
  let busy = $state(false)

  function open(c: CommandStep) {
    editing = c.id
    lines = [...c.lines]
  }

  async function run(action: () => Promise<{ warnings: string[] }>) {
    busy = true
    try {
      const { warnings } = await action()
      for (const w of warnings) toast.warning(w)
      editing = null
      onchanged()
    } catch (e) {
      toast.error("Couldn't change the command", { description: e instanceof Error ? e.message : String(e) })
    } finally {
      busy = false
    }
  }
</script>

<div class="space-y-2">
  <span class="section-label">Commands this job runs</span>
  {#if editsReset.length}
    <div class="flex flex-wrap items-center gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-2 text-xs">
      <span class="flex-1"
        >Your edit to {editsReset.map((l) => l.replace(/:\s*$/, '')).join(', ')} was reset: the job's settings changed that
        command since.</span
      >
      <Button variant="outline" size="sm" onclick={() => api.dismissEditsReset(jobId).then(onchanged)}>OK</Button>
    </div>
  {/if}
  {#if commands.some((c) => c.editable)}
    <p class="text-xs text-muted-foreground">
      You can edit the encodes' and the mux's commands. Do it last: when a setting changes an edited command,
      VideoForge's own command comes back.
    </p>
  {/if}
  {#each commands as c (c.id)}
    <div class="rounded-lg border bg-muted/50 p-2">
      <div class="flex items-center gap-2">
        <span class="flex-1 text-xs font-medium text-foreground">{c.label}</span>
        {#if c.generated}<Badge variant="secondary">Edited</Badge>{/if}
        {#if c.editable && editing !== c.id}
          <Button variant="ghost" size="sm" disabled={!editable || busy} onclick={() => open(c)}
            ><PencilIcon />Edit</Button
          >
        {:else if !c.editable && c.lines.length}
          <!-- why this command can't be edited (a rule set refuses, the mux is completed later, …) -->
          <Tip text={c.reason}>
            <span class="flex items-center gap-1 px-2 text-xs text-muted-foreground" aria-label={c.reason}
              ><LockIcon class="size-3.5" />Can't edit</span
            >
          </Tip>
        {/if}
      </div>
      {#if editing === c.id}
        <div class="mt-1 space-y-2">
          {#each lines as _, i (i)}
            <Textarea
              class="min-h-20 font-mono text-xs"
              bind:value={lines[i]}
              spellcheck="false"
              aria-label="{c.label}, command {i + 1}"
            />
          {/each}
          {#if lines.length > 1}
            <p class="text-xs text-muted-foreground">The first command's output is piped into the second.</p>
          {/if}
          <div class="flex flex-wrap gap-2">
            <Button size="sm" disabled={busy} onclick={() => run(() => api.editCommand(jobId, c.id, lines))}
              >Save</Button
            >
            {#if c.generated}
              <Button
                size="sm"
                variant="outline"
                disabled={busy}
                onclick={() => run(() => api.resetCommand(jobId, c.id))}>Reset to VideoForge's</Button
              >
            {/if}
            <Button size="sm" variant="ghost" disabled={busy} onclick={() => (editing = null)}>Cancel</Button>
          </div>
        </div>
      {:else}
        <code class="block text-xs break-all text-muted-foreground">{c.command}</code>
        {#if c.generated}
          <details class="mt-1 text-xs">
            <summary class="cursor-pointer text-muted-foreground">VideoForge's command</summary>
            <code class="block break-all text-muted-foreground">{c.generated.join(' | ')}</code>
          </details>
        {/if}
      {/if}
    </div>
  {:else}
    <p class="text-sm text-muted-foreground">Available once the source is probed.</p>
  {/each}
</div>
