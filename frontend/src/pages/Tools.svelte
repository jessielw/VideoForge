<script lang="ts">
  // Tools: utilities that work on files without a job or the queue, each a tab: Batch extract (gMKVExtract's job
  // over many MKVs), Header edit (mkvpropedit's) and Batch index (sources indexed ahead of their jobs).
  import DatabaseZapIcon from '@lucide/svelte/icons/database-zap'
  import FilePenLineIcon from '@lucide/svelte/icons/file-pen-line'
  import PackageOpenIcon from '@lucide/svelte/icons/package-open'
  import * as Tabs from '$lib/components/ui/tabs'
  import BatchExtract from '../components/BatchExtract.svelte'
  import BatchIndex from '../components/BatchIndex.svelte'
  import HeaderEditor from '../components/HeaderEditor.svelte'

  const TOOLS = [
    {
      id: 'extract',
      label: 'Batch extract',
      icon: PackageOpenIcon,
      blurb: 'Write tracks, attachments, chapters and tags out of many MKVs at once.',
    },
    {
      id: 'header',
      label: 'Header edit',
      icon: FilePenLineIcon,
      blurb: 'Change track names, languages, flags and titles in place, with no remux.',
    },
    {
      id: 'index',
      label: 'Batch index',
      icon: DatabaseZapIcon,
      blurb: 'Index many sources ahead of their jobs, so their previews open at once.',
    },
  ] as const
  let tool = $state<(typeof TOOLS)[number]['id']>('extract')
  const active = $derived(TOOLS.find((t) => t.id === tool) ?? TOOLS[0])
</script>

<Tabs.Root bind:value={tool} class="flex h-full flex-col gap-0 p-6 max-sm:p-3">
  <header class="flex flex-col gap-1">
    <div class="flex flex-wrap items-baseline gap-x-3 gap-y-1">
      <h1 tabindex="-1" class="text-xl font-semibold outline-none">Tools</h1>
      <span class="text-sm text-muted-foreground">{active.blurb}</span>
    </div>
    <div class="mt-2 border-b">
      <Tabs.List
        variant="line"
        aria-label="Tools"
        class="-mb-px h-10 justify-start gap-2 p-0 max-sm:max-w-full max-sm:overflow-x-auto max-sm:[scrollbar-width:none]"
      >
        {#each TOOLS as t (t.id)}
          {@const Icon = t.icon}
          <Tabs.Trigger
            value={t.id}
            class="h-full flex-none rounded-none px-3 after:!bottom-0 data-active:after:!opacity-100"
            ><Icon />{t.label}</Tabs.Trigger
          >
        {/each}
      </Tabs.List>
    </div>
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
