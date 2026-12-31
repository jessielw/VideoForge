<script lang="ts">
  // Settings: the GPU that measures CVVDP. A choice only with something to choose.
  import { NativeSelect } from '$lib/components/ui/native-select'
  import { api } from '../lib/api'
  import type { CvvdpGpus } from '../lib/types'

  let { value, onchange }: { value: string; onchange: (gpu: string) => Promise<unknown> } = $props()

  let found = $state<CvvdpGpus | null>(null)
  let failed = $state('')

  async function load() {
    try {
      found = await api.cvvdp()
      failed = ''
    } catch (e) {
      failed = e instanceof Error ? e.message : String(e)
    }
  }
  void load()

  const gpus = $derived(found?.gpus ?? [])
  const choice = $derived(gpus.length > 1 || gpus.some((g) => g.software) || value !== '')
  const missing = $derived(value !== '' && !gpus.some((g) => g.name === value))
  const software = $derived(gpus.some((g) => g.software && g.name === found?.gpu))

  async function pick(gpu: string) {
    await onchange(gpu)
    await load()
  }
</script>

<div class="space-y-1 text-sm">
  {#if !found}
    <p class="text-xs text-muted-foreground">{failed || 'Looking for a GPU for CVVDP…'}</p>
  {:else}
    {#if choice}
      <label class="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span class="text-muted-foreground">Measure CVVDP on</span>
        <NativeSelect {value} onchange={(e) => pick(e.currentTarget.value)}>
          <option value="">The fastest GPU</option>
          {#each gpus as g (g.name)}<option value={g.name}>{g.name}{g.software ? ' (the CPU, very slow)' : ''}</option
            >{/each}
          {#if missing}<option {value}>{value} (not found)</option>{/if}
        </NativeSelect>
      </label>
    {/if}
    <p class="text-xs text-muted-foreground">
      {#if found.gpu}CVVDP runs on {found.gpu}.{:else}CVVDP isn't measured: {found.error}.{/if}
      {#if software}This is the CPU: the scores are the same, but a test encode can take an hour longer.{/if}
    </p>
  {/if}
</div>
