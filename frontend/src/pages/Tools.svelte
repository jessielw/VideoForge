<script lang="ts">
  // Tools: utilities that work on files without a job or the queue, each a tab: Batch extract (gMKVExtract's job
  // over many MKVs), Header edit (mkvpropedit's) and Batch index (sources indexed ahead of their jobs).
  import * as Tabs from '$lib/components/ui/tabs'
  import BatchExtract from '../components/BatchExtract.svelte'
  import BatchIndex from '../components/BatchIndex.svelte'
  import HeaderEditor from '../components/HeaderEditor.svelte'

  const TOOLS = [
    { id: 'extract', label: 'Batch extract' },
    { id: 'header', label: 'Header edit' },
    { id: 'index', label: 'Batch index' },
  ] as const
  let tool = $state<(typeof TOOLS)[number]['id']>('extract')
</script>

<Tabs.Root bind:value={tool} class="flex h-full flex-col gap-0 p-6 max-sm:p-3">
  <header class="flex flex-wrap items-center gap-x-6 gap-y-2">
    <h1 tabindex="-1" class="text-xl font-semibold outline-none">Tools</h1>
    <Tabs.List variant="line" aria-label="Tools" class="h-9">
      {#each TOOLS as t (t.id)}
        <Tabs.Trigger value={t.id} class="px-3">{t.label}</Tabs.Trigger>
      {/each}
    </Tabs.List>
  </header>
  <Tabs.Content value="extract" class="mt-4 min-h-0 flex-1">
    <BatchExtract />
  </Tabs.Content>
  <Tabs.Content value="header" class="mt-4 min-h-0 flex-1">
    <HeaderEditor />
  </Tabs.Content>
  <Tabs.Content value="index" class="mt-4 min-h-0 flex-1">
    <BatchIndex />
  </Tabs.Content>
</Tabs.Root>
