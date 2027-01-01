<script lang="ts">
  // The Fine-tune part of the CRF search and settings optimizer cards: closed until opened, with a way back to the
  // defaults of the values (searchGoal's Tune) it holds.
  import type { Snippet } from 'svelte'
  import { searchGoal as goal, type Tune } from '../lib/searchGoal.svelte'
  import { Button } from '$lib/components/ui/button'

  let { changed, defaults, children }: { changed: boolean; defaults: Partial<Tune>; children: Snippet } = $props()
</script>

<details class="rounded-lg border bg-muted/20 text-sm">
  <summary class="cursor-pointer px-3 py-2">Fine-tune{changed ? ' (changed)' : ''}</summary>
  <div class="space-y-3 border-t p-3">
    {@render children()}
    {#if changed}<Button size="sm" variant="outline" onclick={() => goal.setTune(defaults)}>Back to the defaults</Button
      >{/if}
  </div>
</details>
