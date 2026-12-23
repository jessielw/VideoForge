<script lang="ts">
  // Which machine jobs run on ("" for any).
  import { NativeSelect } from '$lib/components/ui/native-select'
  import { runOnChoices } from '../lib/nodes'
  import { app } from '../lib/state.svelte'

  let {
    value,
    label = 'Run on',
    disabled = false,
    onchange,
  }: { value: string; label?: string; disabled?: boolean; onchange: (node: string) => void } = $props()
</script>

<NativeSelect aria-label={label} {disabled} {value} onchange={(e) => onchange(e.currentTarget.value)}>
  {#each runOnChoices(app.nodes) as choice (choice.value)}<option value={choice.value}>{choice.label}</option>{/each}
</NativeSelect>
