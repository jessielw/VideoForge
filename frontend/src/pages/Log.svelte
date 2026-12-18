<script lang="ts">
  import { copyText } from '../lib/clipboard'
  // Jobs: everything the jobs printed since the page opened, optionally one job only.
  // App: the server session's own log (start, settings, jobs started and finished, errors), from its file.
  import { tick } from 'svelte'
  import CheckIcon from '@lucide/svelte/icons/check'
  import CopyIcon from '@lucide/svelte/icons/copy'
  import RefreshCwIcon from '@lucide/svelte/icons/refresh-cw'
  import { Button } from '$lib/components/ui/button'
  import { Checkbox } from '$lib/components/ui/checkbox'
  import { NativeSelect } from '$lib/components/ui/native-select'
  import * as Tabs from '$lib/components/ui/tabs'
  import { api } from '../lib/api'
  import { app } from '../lib/state.svelte'
  import Tip from '../components/Tip.svelte'

  const APP_POLL_MS = 3000

  let view = $state('jobs') // 'jobs' | 'app'
  let filter = $state<string>('')
  let follow = $state(true)
  let box = $state<HTMLPreElement>()

  let appLines = $state<string[]>([])
  let appPath = $state<string | null>(null)
  let appFolder = $state('')
  let appError = $state('')
  let appLoaded = $state(false)
  let loading = $state(false)
  let copied = $state('')

  const lines = $derived(filter ? app.log.filter((l) => l.job === filter) : app.log)
  const jobs = $derived([...new Set(app.log.map((l) => l.job).filter((j): j is string => !!j))])

  function tone(line: string): string {
    const low = line.toLowerCase()
    if (/error|failed|traceback|invalid/.test(low)) return 'text-destructive'
    if (/warn|skipped|cancel/.test(low)) return 'text-warning'
    if (line.startsWith('== ') || line.startsWith('### ')) return 'font-semibold text-primary'
    return ''
  }

  // An app log line: "<date> <time> LEVEL   logger: message"; a traceback's lines carry no level.
  function appTone(line: string): string {
    if (/^\S+ \S+ (ERROR|CRITICAL)\b/.test(line)) return 'text-destructive'
    if (/^\S+ \S+ WARNING\b/.test(line)) return 'text-warning'
    return ''
  }

  async function loadApp() {
    loading = true
    try {
      const got = await api.appLog()
      const same = got.lines.length === appLines.length && got.lines.at(-1) === appLines.at(-1)
      if (!same) appLines = got.lines
      appPath = got.path
      appFolder = got.folder
      appError = ''
    } catch (e) {
      appError = e instanceof Error ? e.message : String(e)
    } finally {
      loading = false
      appLoaded = true
    }
  }

  // The App tab reads the file on opening, and every few seconds while Follow is on.
  $effect(() => {
    if (view !== 'app') return
    void loadApp()
    if (!follow) return
    const timer = setInterval(() => {
      if (!loading && document.visibilityState === 'visible') void loadApp()
    }, APP_POLL_MS)
    return () => clearInterval(timer)
  })

  async function copy(what: string, text: string) {
    try {
      await copyText(text)
      copied = what
      setTimeout(() => (copied = ''), 1500)
    } catch {
      /* the browser refused both ways of copying */
    }
  }

  $effect(() => {
    void (view === 'app' ? appLines : lines.length)
    if (follow) tick().then(() => box && (box.scrollTop = box.scrollHeight))
  })
</script>

<div class="flex h-full flex-col gap-3 p-6 max-sm:p-3">
  <header class="flex flex-wrap items-center gap-3">
    <h1 tabindex="-1" class="text-xl font-semibold outline-none">Log</h1>
    <Tabs.Root bind:value={view}>
      <Tabs.List>
        <Tabs.Trigger value="jobs" class="px-3">Jobs</Tabs.Trigger>
        <Tabs.Trigger value="app" class="px-3">App</Tabs.Trigger>
      </Tabs.List>
    </Tabs.Root>
    {#if view === 'jobs'}
      <NativeSelect bind:value={filter} class="min-w-0" aria-label="Job">
        <option value="">All jobs</option>
        {#each jobs as id (id)}<option value={id}>{app.jobName(id)}</option>{/each}
      </NativeSelect>
    {/if}
    <label class="flex items-center gap-2 text-sm text-muted-foreground"><Checkbox bind:checked={follow} />Follow</label
    >
    {#if view === 'jobs'}
      <Button variant="outline" class="ml-auto" onclick={() => (app.log = [])}>Clear</Button>
    {:else}
      <div class="ml-auto flex items-center gap-2">
        <Button variant="outline" disabled={loading} onclick={loadApp}>
          <RefreshCwIcon class={loading ? 'animate-spin' : ''} />Refresh
        </Button>
        <Button variant="outline" disabled={!appLines.length} onclick={() => copy('lines', appLines.join('\n'))}>
          {#if copied === 'lines'}<CheckIcon />{:else}<CopyIcon />{/if}Copy
        </Button>
      </div>
    {/if}
  </header>

  {#if view === 'app'}
    {#if appError}
      <div role="alert" class="text-sm text-destructive">Couldn't load the app log: {appError}</div>
    {/if}
    <div class="flex min-w-0 items-center gap-2 text-xs text-muted-foreground">
      {#if appPath}
        <span class="shrink-0">This session's file:</span>
        <code class="min-w-0 truncate rounded bg-muted px-1.5 py-0.5 font-mono" title={appPath}>{appPath}</code>
        <Tip class="shrink-0" text="Copy the path">
          <Button variant="ghost" size="icon-sm" aria-label="Copy the path" onclick={() => copy('path', appPath ?? '')}>
            {#if copied === 'path'}<CheckIcon />{:else}<CopyIcon />{/if}
          </Button>
        </Tip>
        <span class="max-sm:hidden">The newest 50 sessions are kept in the same folder. Shows the last 2000 lines.</span
        >
      {:else if appLoaded && !appError}
        <span
          >No log file this session (the data folder {appFolder} couldn't be written): the log goes to the console only.</span
        >
      {/if}
    </div>
  {/if}

  <!-- svelte-ignore a11y_no_noninteractive_tabindex (a scrolling region: keyboard users scroll it once focused) -->
  <pre
    bind:this={box}
    tabindex="0"
    role="region"
    aria-label={view === 'app' ? 'App log' : 'Log output'}
    class="min-h-0 flex-1 overflow-auto rounded-lg border bg-card p-3 font-mono text-xs leading-relaxed max-sm:p-2 max-sm:wrap-anywhere max-sm:whitespace-pre-wrap max-sm:[&>div]:pl-4 max-sm:[&>div]:-indent-4">{#if view === 'app'}{#each appLines as line, i (i)}<div
          class={appTone(line)}>{line}</div>{:else}<span class="text-muted-foreground"
          >{appLoaded ? 'Nothing logged yet.' : 'Loading…'}</span
        >{/each}{:else}{#each lines as l, i (i)}<div class={tone(l.line)}>{filter
            ? ''
            : `${app.jobName(l.job)}: `}{l.line}</div>{:else}<span class="text-muted-foreground"
          >Output from probes and runs appears here.</span
        >{/each}{/if}</pre>
</div>
