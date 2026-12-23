<script lang="ts">
  // Which jobs set to any machine a machine runs: their encoders and output resolution.
  import { NativeSelect } from '$lib/components/ui/native-select'
  import { RESOLUTIONS, TAKES_KINDS } from '../lib/nodes'
  import type { Takes } from '../lib/types'

  let { value = $bindable() }: { value: Takes } = $props()

  const kinds = TAKES_KINDS.map(([kind]) => kind)
  const takes = (kind: string) => value.encoders === null || value.encoders.includes(kind)

  function toggle(kind: string, on: boolean) {
    const next = kinds.filter((k) => (k === kind ? on : takes(k)))
    value.encoders = next.length === kinds.length ? null : next
  }
</script>

<fieldset class="space-y-2">
  <legend class="mb-1.5">Jobs it takes</legend>
  <p class="text-xs text-muted-foreground">
    Only for jobs set to any machine. A job you send here with "Run on" runs whatever these say.
  </p>
  <div class="flex flex-wrap gap-x-4 gap-y-2" role="group" aria-label="Encoders it takes">
    {#each TAKES_KINDS as [kind, label] (kind)}
      <label class="flex items-center gap-2">
        <input type="checkbox" checked={takes(kind)} onchange={(e) => toggle(kind, e.currentTarget.checked)} />{label}
      </label>
    {/each}
  </div>
  <div class="flex flex-wrap items-center gap-2">
    <span>Output resolution</span>
    <NativeSelect aria-label="Lowest resolution" bind:value={value.min_resolution}>
      <option value="">No minimum</option>
      {#each RESOLUTIONS as r (r)}<option value={r}>{r}</option>{/each}
    </NativeSelect>
    <span>to</span>
    <NativeSelect aria-label="Highest resolution" bind:value={value.max_resolution}>
      <option value="">No maximum</option>
      {#each RESOLUTIONS as r (r)}<option value={r}>{r}</option>{/each}
    </NativeSelect>
  </div>
</fieldset>
