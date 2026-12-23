<script lang="ts">
  // Settings › Nodes: the machines jobs run on, in the order they take jobs. Adding one shows its key once, in a
  // command to paste there. Shared by every profile, like the queue.
  import { onMount } from 'svelte'
  import { toast } from 'svelte-sonner'
  import ArrowDownIcon from '@lucide/svelte/icons/arrow-down'
  import ArrowUpIcon from '@lucide/svelte/icons/arrow-up'
  import CopyIcon from '@lucide/svelte/icons/copy'
  import PlusIcon from '@lucide/svelte/icons/plus'
  import XIcon from '@lucide/svelte/icons/x'
  import { Button } from '$lib/components/ui/button'
  import { Checkbox } from '$lib/components/ui/checkbox'
  import * as Dialog from '$lib/components/ui/dialog'
  import { Input } from '$lib/components/ui/input'
  import RunOnSelect from './RunOnSelect.svelte'
  import TakesFields from './TakesFields.svelte'
  import Tip from './Tip.svelte'
  import { api } from '../lib/api'
  import { copyText } from '../lib/clipboard'
  import { moved, nodeCommand, nodeStatus, onlyLocal, takesText } from '../lib/nodes'
  import { app } from '../lib/state.svelte'
  import type { Machine, MachineUsage, NodeAccess, NodeRule, NodesState, Takes } from '../lib/types'

  const ACCESS: { id: NodeAccess; label: string; about: string }[] = [
    { id: 'same', label: 'Same paths', about: 'It sees your files at the same paths as this machine.' },
    { id: 'mapped', label: 'Mapped paths', about: 'It sees the same share, but under other paths.' },
    { id: 'transfer', label: 'No shared storage', about: 'It downloads each source and uploads the finished file.' },
  ]

  const USAGE_POLL_MS = 3000
  let loadError = $state('')
  let usage = $state<Record<string, MachineUsage | null>>({})
  let busy = $state(false)
  let announcement = $state('')
  let error = $state('')
  let dialog = $state<
    | { kind: 'new' }
    | { kind: 'key'; id: string; name: string; key: string }
    | { kind: 'edit' | 'rekey' | 'remove'; node: Machine }
    | null
  >(null)
  // the forms' fields
  let name = $state('')
  let access = $state<NodeAccess>('same')
  let rules = $state<NodeRule[]>([])
  let cacheGb = $state(200)
  let limits = $state<Machine['concurrency']>(null)
  let takes = $state<Takes>({ encoders: null, min_resolution: '', max_resolution: '' })
  let testing = $state('')
  let tests = $state<Record<string, { ok: boolean; text: string }>>({})

  const message = (e: unknown) => (e instanceof Error ? e.message : String(e))
  // The dialog's node as it is now: a connection made meanwhile shows
  const live = $derived(
    dialog && dialog.kind !== 'new' && dialog.kind !== 'key'
      ? app.nodes.find((n) => n.id === (dialog as { node: Machine }).node.id)
      : undefined,
  )
  const command = $derived(dialog?.kind === 'key' ? nodeCommand(location.origin, dialog.key, dialog.name) : '')
  const waiting = $derived(
    dialog?.kind === 'key' ? app.nodes.find((n) => n.id === (dialog as { id: string }).id) : null,
  )

  onMount(async () => {
    try {
      app.useNodes(await api.nodes())
    } catch (e) {
      loadError = message(e)
    }
  })

  // How busy the machines are, while this page is open and on screen.
  $effect(() => {
    let asking = false
    const ask = async () => {
      if (asking || document.visibilityState !== 'visible') return
      asking = true
      try {
        usage = await api.nodesUsage()
      } catch {
        usage = {} // the hub doesn't answer: old numbers would look like now's
      } finally {
        asking = false
      }
    }
    void ask()
    const timer = setInterval(ask, USAGE_POLL_MS)
    document.addEventListener('visibilitychange', ask)
    return () => {
      clearInterval(timer)
      document.removeEventListener('visibilitychange', ask)
    }
  })

  async function run(what: () => Promise<NodesState>): Promise<NodesState | null> {
    busy = true
    error = ''
    try {
      const state = await what()
      app.useNodes(state)
      return state
    } catch (e) {
      error = message(e)
      if (!dialog) toast.error("Couldn't change the machine", { description: error })
      return null
    } finally {
      busy = false
    }
  }

  async function move(node: Machine, by: -1 | 1) {
    const ids = moved(
      app.nodes.map((n) => n.id),
      node.id,
      by,
    )
    if (await run(() => api.orderNodes(ids)))
      announcement = `${node.name} is now ${ids.indexOf(node.id) + 1} of ${ids.length}`
  }

  function open(next: NonNullable<typeof dialog>) {
    error = ''
    tests = {}
    name = ''
    access = 'same'
    if (next.kind === 'edit') {
      name = next.node.name
      access = next.node.access
      rules = $state.snapshot(next.node.rules)
      cacheGb = next.node.cache_gb
      limits = $state.snapshot(next.node.concurrency)
      takes = $state.snapshot(next.node.takes)
      if (!rules.length) rules = [{ hub: '', node: '' }]
    }
    dialog = next
  }

  async function add() {
    const made = (await run(() => api.addNode(name, access))) as (NodesState & { id: string; key: string }) | null
    if (made) dialog = { kind: 'key', id: made.id, name: name.trim(), key: made.key }
  }

  async function rekey(node: Machine) {
    const made = (await run(() => api.newNodeKey(node.id))) as (NodesState & { id: string; key: string }) | null
    if (made) dialog = { kind: 'key', id: node.id, name: node.name, key: made.key }
  }

  // What's sent: the access only when it changed (a node that's running a job refuses another)
  function changes(node: Machine) {
    if (node.local) return { takes: $state.snapshot(takes) }
    return {
      name,
      takes: $state.snapshot(takes),
      ...(access === node.access ? {} : { access }),
      ...(access === 'mapped' ? { rules: $state.snapshot(rules) } : {}),
      ...(access === 'transfer' ? { cache_gb: Number(cacheGb) } : {}),
      concurrency: $state.snapshot(limits),
    }
  }

  async function save(node: Machine) {
    if (await run(() => api.updateNode(node.id, changes(node)))) dialog = null
  }

  // The rules are saved first: the server maps the path with them
  async function test(node: Machine, path: string) {
    if (!(await run(() => api.updateNode(node.id, changes(node))))) return
    testing = path
    try {
      const r = await api.testNodePath(node.id, path)
      tests[path] = r.ok
        ? { ok: true, text: `${node.name} sees it at ${r.node_path} and can write there` }
        : { ok: false, text: r.node_path ? `${r.error} (${r.node_path})` : r.error }
    } catch (e) {
      tests[path] = { ok: false, text: message(e) }
    } finally {
      testing = ''
    }
  }

  async function copy(text: string, what: string) {
    try {
      await copyText(text)
      toast.success(`${what} copied`)
    } catch (e) {
      toast.error(message(e))
    }
  }

  const running = (n: Machine) =>
    app.jobs.filter((j) => j.status === 'running' && (n.local ? !j.on_node : j.on_node === n.id)).length

  function detail(n: Machine): string {
    const tools = Object.keys(n.tools).length
    return [
      n.local ? '' : (ACCESS.find((a) => a.id === n.access)?.label ?? ''),
      running(n) ? `${running(n)} running` : '',
      !n.local && n.online ? `${n.windows ? 'Windows' : 'Linux'}, ${tools} tool${tools === 1 ? '' : 's'} found` : '',
    ]
      .filter(Boolean)
      .join(' · ')
  }
</script>

<section class="col-span-full min-w-0 space-y-3" aria-label="Machines">
  <h2 class="font-medium">Machines</h2>
  <p class="max-w-[75ch] text-sm text-muted-foreground">
    Add other computers as nodes, and this page's queue runs jobs on them too. When several are free, the first in this
    list takes the next job.
  </p>
  {#if loadError}<p class="text-sm text-destructive" role="alert">{loadError}</p>{/if}
  <ul class="max-w-3xl divide-y rounded-md border">
    {#each app.nodes as node, i (node.id)}
      {@const status = nodeStatus(node)}
      <li class="flex flex-wrap items-center gap-x-3 gap-y-2 px-3 py-2 text-sm" aria-label={node.name}>
        <div class="flex shrink-0">
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label={`Move ${node.name} up`}
            aria-disabled={busy || i === 0}
            class={i === 0 ? 'opacity-50' : ''}
            onclick={() => !busy && i > 0 && move(node, -1)}><ArrowUpIcon /></Button
          >
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label={`Move ${node.name} down`}
            aria-disabled={busy || i === app.nodes.length - 1}
            class={i === app.nodes.length - 1 ? 'opacity-50' : ''}
            onclick={() => !busy && i < app.nodes.length - 1 && move(node, 1)}><ArrowDownIcon /></Button
          >
        </div>
        <div class="min-w-48 flex-1">
          <p><span class="font-medium">{node.name}</span> <span class="ml-1 {status.tone}">{status.text}</span></p>
          {#if detail(node)}<p class="text-xs text-muted-foreground">{detail(node)}</p>{/if}
          {#if app.nodes.length > 1 && takesText(node.takes)}
            <p class="text-xs text-muted-foreground">{takesText(node.takes)}</p>
          {/if}
          {#if node.online && usage[node.id]}{@render load(node, usage[node.id]!)}{/if}
          {#each node.rule_sets.filter((r) => r.problem) as r (r.id)}
            <p class="text-xs text-destructive">{r.problem}. Its jobs don't run there until then.</p>
          {/each}
        </div>
        <label class="flex items-center gap-2">
          <Checkbox
            checked={node.enabled}
            disabled={busy}
            aria-label={`${node.name} takes jobs`}
            onCheckedChange={(on) => run(() => api.updateNode(node.id, { enabled: on === true }))}
          />Takes jobs
        </label>
        {#if app.nodes.length > 1}
          <div class="flex flex-wrap gap-1">
            <Button
              size="sm"
              variant="outline"
              aria-label={`Set up ${node.name}`}
              onclick={() => open({ kind: 'edit', node })}>Set up…</Button
            >
            {#if !node.local}
              <Button
                size="sm"
                variant="ghost"
                aria-label={`New key for ${node.name}`}
                onclick={() => open({ kind: 'rekey', node })}>New key…</Button
              >
              <Button
                size="sm"
                variant="ghost"
                aria-label={`Remove ${node.name}`}
                onclick={() => open({ kind: 'remove', node })}>Remove…</Button
              >
            {/if}
          </div>
        {/if}
      </li>
    {/each}
  </ul>
  <p class="sr-only" role="status">{announcement}</p>
  <Button variant="outline" onclick={() => open({ kind: 'new' })}><PlusIcon />Add node…</Button>
  {#if app.nodes.length > 1}
    <div class="flex flex-wrap items-center gap-2 text-sm">
      <span>New jobs run on</span>
      <RunOnSelect
        label="New jobs run on"
        value={app.defaultNode}
        disabled={busy}
        onchange={(node) => run(() => api.setDefaultNode(node))}
      />
    </div>
    <p class="max-w-[75ch] text-xs text-muted-foreground">
      This machine's job limits are in Queue & indexing. Turn off "Takes jobs" for it to only control the others.
      Previews, indexing, test encodes and jobs with edited commands always run here.
    </p>
  {/if}
</section>

{#snippet load(node: Machine, now: MachineUsage)}
  {@const ram = (now.ram_used / now.ram_total) * 100}
  <div class="readout mt-1 flex flex-col gap-1 text-xs text-muted-foreground *:whitespace-nowrap">
    <span class="flex max-w-full items-center gap-1.5"
      >CPU <meter min="0" max="100" value={now.cpu ?? 0} style="--p:{now.cpu ?? 0}%" aria-label={`${node.name} CPU`}
      ></meter>
      <span class="min-w-8">{now.cpu === null ? '…' : `${Math.round(now.cpu)}%`}</span></span
    >
    <span class="flex max-w-full items-center gap-1.5"
      >RAM <meter min="0" max="100" value={ram} style="--p:{ram}%" aria-label={`${node.name} RAM`}></meter>
      {(now.ram_used / 2 ** 30).toFixed(1)} of {(now.ram_total / 2 ** 30).toFixed(1)} GB</span
    >
    {#if now.temperature !== null}<span>CPU temperature {Math.round(now.temperature)} °C</span>{/if}
  </div>
{/snippet}

{#snippet accessChoice()}
  <fieldset class="space-y-2">
    <legend class="mb-1.5">How it gets your files</legend>
    {#each ACCESS as a (a.id)}
      <label class="flex items-start gap-2">
        <input type="radio" name="node-access" class="mt-1" value={a.id} bind:group={access} />
        <span>{a.label}<span class="block text-xs text-muted-foreground">{a.about}</span></span>
      </label>
    {/each}
  </fieldset>
{/snippet}

<Dialog.Root
  open={dialog !== null}
  onOpenChange={(value) => {
    if (!value && !busy) dialog = null
  }}
>
  <Dialog.Content
    class={dialog?.kind === 'edit' || dialog?.kind === 'key'
      ? 'max-h-[90dvh] overflow-y-auto sm:max-w-2xl'
      : 'sm:max-w-md'}
    showCloseButton={!busy}
  >
    {#if dialog?.kind === 'new'}
      <Dialog.Header>
        <Dialog.Title>Add node</Dialog.Title>
        <Dialog.Description>Another computer with this version of VideoForge installed.</Dialog.Description>
      </Dialog.Header>
      <form
        id="node-form"
        class="space-y-4 text-sm"
        onsubmit={(e) => {
          e.preventDefault()
          add()
        }}
      >
        <label class="block space-y-1.5">
          <span>Name</span>
          <Input bind:value={name} disabled={busy} maxlength={60} autocomplete="off" placeholder="encoder-1" />
        </label>
        {@render accessChoice()}
      </form>
    {:else if dialog?.kind === 'key'}
      <Dialog.Header>
        <Dialog.Title>Start {dialog.name}</Dialog.Title>
        <Dialog.Description>
          Copy this command to that computer. The key is shown only now, so copy it before you close this.
        </Dialog.Description>
      </Dialog.Header>
      <div class="space-y-3 text-sm">
        <div class="flex items-start gap-2">
          <code class="min-w-0 flex-1 rounded-md border bg-muted p-2 text-xs break-all">{command}</code>
          <Button size="icon-sm" variant="outline" aria-label="Copy command" onclick={() => copy(command, 'Command')}
            ><CopyIcon /></Button
          >
        </div>
        {#if onlyLocal(location.origin)}
          <p class="text-warning">
            Change {location.hostname} to this computer's address on your network. VideoForge must listen on it too: start
            it with <code class="text-xs">--host 0.0.0.0</code>.
          </p>
        {/if}
        <p class="text-xs text-muted-foreground">
          <strong class="font-medium text-foreground">Windows:</strong> start VideoForge there, right-click its tray
          icon, choose <strong class="font-medium text-foreground">Run as a node…</strong> and paste it. Or run it in a terminal.
        </p>
        <p class="text-xs text-muted-foreground">
          In Docker, run the image's <code>videoforge node</code> with VIDEOFORGE_HUB, VIDEOFORGE_NODE_KEY and VIDEOFORGE_NODE_NAME
          set. A hub can run code on its nodes, so keep the key to yourself.
        </p>
        <p role="status" class={waiting?.online ? 'text-success' : 'text-muted-foreground'}>
          {waiting?.online
            ? `${dialog.name} is connected.`
            : waiting?.problem || `Waiting for ${dialog.name} to connect…`}
        </p>
      </div>
    {:else if dialog?.kind === 'edit'}
      {@const node = live ?? dialog.node}
      <Dialog.Header><Dialog.Title>Set up {dialog.node.name}</Dialog.Title></Dialog.Header>
      <form
        id="node-form"
        class="space-y-5 text-sm"
        onsubmit={(e) => {
          e.preventDefault()
          save(node)
        }}
      >
        {#if !node.local}
          <label class="block space-y-1.5">
            <span>Name</span>
            <Input bind:value={name} disabled={busy} maxlength={60} autocomplete="off" />
          </label>
          {@render accessChoice()}
        {/if}
        {#if access === 'mapped'}
          <fieldset class="space-y-2">
            <legend class="mb-1.5">Folders</legend>
            <p class="text-xs text-muted-foreground">
              Sources and output folders have to be in one of these. The longest folder that matches is used.
            </p>
            {#each rules as rule, i (i)}
              <div class="space-y-1">
                <div class="flex flex-wrap items-center gap-2">
                  <Input
                    class="min-w-40 flex-1"
                    aria-label={`Folder ${i + 1} on this machine`}
                    placeholder="On this machine, e.g. Z:\media"
                    bind:value={rule.hub}
                  />
                  <Input
                    class="min-w-40 flex-1"
                    aria-label={`Folder ${i + 1} on the node`}
                    placeholder="On the node, e.g. /mnt/media"
                    bind:value={rule.node}
                  />
                  <Tip
                    text={node.online ? 'Saves, then checks that the node has the same folder' : 'The node is offline'}
                  >
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={busy || !node.online || !!testing || !rule.hub.trim() || !rule.node.trim()}
                      onclick={() => test(node, rule.hub)}>{testing === rule.hub ? 'Testing…' : 'Test'}</Button
                    >
                  </Tip>
                  <Button
                    size="icon-sm"
                    variant="ghost"
                    aria-label={`Remove folder ${i + 1}`}
                    onclick={() => (rules = rules.filter((_, n) => n !== i))}><XIcon /></Button
                  >
                </div>
                <p role="status" class="text-xs {tests[rule.hub]?.ok ? 'text-success' : 'text-destructive'}">
                  {tests[rule.hub]?.text ?? ''}
                </p>
              </div>
            {/each}
            <Button size="sm" variant="outline" onclick={() => (rules = [...rules, { hub: '', node: '' }])}
              ><PlusIcon />Add folder</Button
            >
          </fieldset>
        {:else if access === 'transfer'}
          <label class="block space-y-1.5">
            <span>Keep up to (GB)</span>
            <Input type="number" min="1" step="1" class="w-28" bind:value={cacheGb} />
            <span class="block text-xs text-muted-foreground"
              >Downloaded sources and work files stay on the node, so a job can go on or run again. The oldest finished
              ones go first.</span
            >
          </label>
        {/if}
        <TakesFields bind:value={takes} />
        {#if limits}
          <fieldset class="space-y-2">
            <legend class="mb-1.5">Jobs at once</legend>
            <label class="flex items-center gap-2">
              <input type="checkbox" bind:checked={limits.enabled} />Run multiple jobs at once
            </label>
            {#if limits.enabled}
              <label class="flex items-center gap-2"
                ><span class="w-28">Total</span>
                <Input type="number" required min="1" step="1" class="w-20" bind:value={limits.total} /></label
              >
              {#each Object.entries(limits.encoders) as [kind, limit] (kind)}
                {@const label = kind === 'remux' ? 'Remux / reuse' : kind}
                <div class="flex flex-wrap items-center gap-3">
                  <label class="flex items-center gap-2"
                    ><span class="w-28">{label}</span>
                    <Input type="number" required min="1" step="1" class="w-20" bind:value={limit.cap} /></label
                  >
                  <label class="flex items-center gap-2"
                    ><input type="checkbox" aria-label={`${label} runs alone`} bind:checked={limit.run_alone} />Run
                    alone</label
                  >
                </div>
              {/each}
            {/if}
          </fieldset>
        {/if}
        {#if node.online && !node.local}
          <div>
            <p>Rule sets</p>
            <ul class="mt-1 space-y-1 text-xs text-muted-foreground">
              {#each node.rule_sets as r (r.id)}
                <li class="break-words">
                  <span class="text-foreground">{r.id}</span>
                  {r.version}{#if r.problem}<span class="block text-destructive">{r.problem}</span>{/if}
                </li>
              {/each}
            </ul>
          </div>
          <details>
            <summary class="cursor-pointer">Tools it found</summary>
            <ul class="mt-2 space-y-1 text-xs text-muted-foreground">
              {#each Object.entries(node.tools).sort() as [tool, version] (tool)}
                <li class="break-words"><span class="text-foreground">{tool}</span> {version}</li>
              {:else}
                <li>None. Set their paths in that computer's own VideoForge, then start the node again.</li>
              {/each}
            </ul>
            {#if node.work_root}<p class="mt-2 text-xs">Its work folder: {node.work_root}</p>{/if}
          </details>
        {/if}
      </form>
    {:else if dialog?.kind === 'rekey'}
      <Dialog.Header>
        <Dialog.Title>New key for {dialog.node.name}?</Dialog.Title>
        <Dialog.Description>
          The old key stops working now. Start the node again with the new one: a job it's running then goes on after
          its last finished step.
        </Dialog.Description>
      </Dialog.Header>
    {:else if dialog?.kind === 'remove'}
      <Dialog.Header>
        <Dialog.Title>Remove {dialog.node.name}?</Dialog.Title>
        <Dialog.Description>
          Its key stops working, and jobs set to run on it can run on any machine. Files it made stay where they are.
        </Dialog.Description>
      </Dialog.Header>
    {/if}
    {#if error}<p class="text-sm text-destructive" role="alert">{error}</p>{/if}
    <Dialog.Footer>
      {#if dialog?.kind === 'key'}
        <Button onclick={() => (dialog = null)}>Done</Button>
      {:else}
        <Button variant="outline" disabled={busy} onclick={() => (dialog = null)}>Cancel</Button>
        {#if dialog?.kind === 'new'}
          <Button type="submit" form="node-form" disabled={busy || !name.trim()}>Add</Button>
        {:else if dialog?.kind === 'edit'}
          <Button type="submit" form="node-form" disabled={busy || !name.trim()}>Save</Button>
        {:else if dialog?.kind === 'rekey'}
          {@const node = dialog.node}
          <Button disabled={busy} onclick={() => rekey(node)}>Make a new key</Button>
        {:else if dialog?.kind === 'remove'}
          {@const node = dialog.node}
          <Button
            variant="destructive"
            disabled={busy}
            onclick={async () => {
              if (await run(() => api.removeNode(node.id))) dialog = null
            }}>Remove</Button
          >
        {/if}
      {/if}
    </Dialog.Footer>
  </Dialog.Content>
</Dialog.Root>

<style>
  /* A thin bar in the theme's colors, its fill drawn as the background: each engine lays out a meter's own parts
     differently, so those are hidden. */
  meter {
    appearance: none;
    width: 5rem;
    min-width: 1.5rem; /* on a phone the numbers need the room */
    height: 0.375rem;
    border: 0 solid;
    border-radius: 9999px;
    background: linear-gradient(to right, var(--primary) var(--p), var(--muted) 0);
    box-shadow: inset 0 0 0 1px var(--border);
  }
  meter::-webkit-meter-inner-element {
    display: none;
  }
  meter::-moz-meter-bar {
    background: transparent;
  }
</style>
