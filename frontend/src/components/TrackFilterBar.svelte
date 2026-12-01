<script lang="ts">
  // The Tools page's filter row: type, language, format and words of the name narrow a season's tracks; Tick
  // and Untick act on every match in every file.
  import { Button } from '$lib/components/ui/button'
  import { Input } from '$lib/components/ui/input'
  import { NativeSelect } from '$lib/components/ui/native-select'
  import type { FilterChoices, TrackFilter } from '../lib/trackFilter'
  import Tip from './Tip.svelte'

  let {
    filter = $bindable(),
    choices,
    matching,
    picked,
    ontick,
    onclear,
  }: {
    filter: TrackFilter
    choices: FilterChoices
    matching: number // how many items the filter matches
    picked: number // how many are ticked
    ontick: (on: boolean) => void
    onclear: () => void
  } = $props()
  const id = $props.id()
</script>

<div class="flex flex-wrap items-center gap-2 rounded-lg border bg-card p-2" role="group" aria-label="Select by">
  <NativeSelect size="sm" bind:value={filter.kind} aria-label="Type">
    <option value="">Any type</option>
    {#each choices.kinds as k (k.value)}<option value={k.value}>{k.label} ({k.count})</option>{/each}
  </NativeSelect>
  <NativeSelect size="sm" bind:value={filter.language} aria-label="Language">
    <option value="">Any language</option>
    {#each choices.languages as l (l.value)}<option value={l.value}>{l.label} ({l.count})</option>{/each}
  </NativeSelect>
  <NativeSelect size="sm" bind:value={filter.format} aria-label="Format">
    <option value="">Any format</option>
    {#each choices.formats as f (f.value)}<option value={f.value}>{f.label} ({f.count})</option>{/each}
  </NativeSelect>
  <Input
    class="h-7 w-44 text-[0.8rem]"
    placeholder="Name has…"
    aria-label="Name has"
    list="{id}-names"
    bind:value={filter.name}
  />
  <datalist id="{id}-names">
    {#each choices.names as n (n.value)}<option value={n.value}></option>{/each}
  </datalist>
  <Tip text="Tick every match, in every file">
    <Button size="sm" disabled={!matching} onclick={() => ontick(true)}>Tick {matching}</Button>
  </Tip>
  <Button size="sm" variant="outline" disabled={!matching} onclick={() => ontick(false)}>Untick {matching}</Button>
  <Button size="sm" variant="ghost" class="ml-auto" disabled={!picked} onclick={onclear}>Untick all</Button>
</div>
