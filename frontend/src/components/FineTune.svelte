<script lang="ts">
  // The Fine-tune part of the CRF search and settings optimizer cards: closed until opened, with a way back to the
  // defaults for the values (keys of searchGoal's Tune) it holds.
  import type { Snippet } from 'svelte'
  import { searchGoal as goal, TUNE, type Tune } from '../lib/searchGoal.svelte'
  import { Button } from '$lib/components/ui/button'

  let { changed, keys, children }: { changed: boolean; keys: (keyof Tune)[]; children: Snippet } = $props()

  function reset() {
    goal.setTune(Object.fromEntries(keys.map((k) => [k, TUNE[k]])))
  }
</script>

<details class="rounded-lg border bg-muted/20 text-sm">
  <summary class="cursor-pointer px-3 py-2">Fine-tune{changed ? ' (changed)' : ''}</summary>
  <div class="space-y-3 border-t p-3">
    {@render children()}
    {#if changed}<Button size="sm" variant="outline" onclick={reset}>Back to the defaults</Button>{/if}
  </div>
</details>
