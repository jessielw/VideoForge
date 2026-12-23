<script lang="ts">
  import RefreshIcon from '@lucide/svelte/icons/refresh-cw'
  import { Button } from '$lib/components/ui/button'
  import * as Dialog from '$lib/components/ui/dialog'
  import { Input } from '$lib/components/ui/input'
  import { api } from '../lib/api'
  import { pluginUpdates } from '../lib/pluginUpdates.svelte'
  import type { CatalogPlugin, PluginCatalog } from '../lib/types'

  // The repositories plugins and rule sets come from, and what they offer. Adding one is trusting whoever runs it.
  let {
    may_change,
    stamp,
    busy,
    install,
    installError,
  }: {
    may_change: boolean
    stamp: unknown // changes when the installed plugins did
    busy: boolean
    install: (plugin: CatalogPlugin) => Promise<boolean>
    installError: string
  } = $props()

  const id = $props.id()
  let catalog = $state<PluginCatalog | null>(null)
  let reading = $state(false)
  let error = $state('')
  let said = $state('')
  let url = $state('')
  let token = $state('')
  let wanted = $state<CatalogPlugin | null>(null)
  let asked = $state(false) // the dialog's install was tried: the error shown is its own

  async function act(call: () => Promise<PluginCatalog>, done = ''): Promise<boolean> {
    reading = true
    error = said = ''
    try {
      catalog = await call()
      said = done
      void pluginUpdates.look() // the server has just read them: the notice follows
      return true
    } catch (e) {
      error = e instanceof Error ? e.message : String(e)
      return false
    } finally {
      reading = false
    }
  }
  $effect(() => {
    if (stamp) void act(() => api.pluginCatalog())
  })

  async function add(e: SubmitEvent) {
    e.preventDefault()
    if (reading) return
    if (await act(() => api.addPluginRepository(url, token), 'Added. Its plugins are under Available.'))
      url = token = ''
  }

  const ACTIONS: Partial<Record<CatalogPlugin['state'], string>> = {
    new: 'Install',
    update: 'Update',
    replace: 'Replace',
  }
  function standing(p: CatalogPlugin): string {
    if (p.state === 'new') return `${p.version}`
    if (p.state === 'current') return `${p.installed} installed, up to date`
    if (p.state === 'update') return `${p.installed} installed, ${p.version} available`
    if (p.state === 'replace') return `${p.installed} installed from a ZIP. Replace it once to get updates from here`
    if (p.state === 'elsewhere') return 'Installed from another repository. Remove it first to switch'
    if (p.state === 'pending') return 'Changes on next start'
    return `Does not fit: ${p.newer}`
  }
</script>

<div class="space-y-3 pt-3">
  <div class="flex flex-wrap items-center justify-between gap-3">
    <h3 id="plugin-catalog" tabindex="-1" class="font-medium outline-none">Available from repositories</h3>
    {#if catalog?.repositories.length}
      <Button
        variant="outline"
        size="sm"
        disabled={reading || !may_change}
        onclick={() => act(() => api.pluginCatalog(true))}
        ><RefreshIcon />{reading ? 'Reading…' : 'Check for updates'}</Button
      >
    {/if}
  </div>
  {#if catalog?.plugins.length}
    <ul class="divide-y divide-border/60 rounded-xl border bg-card">
      {#each catalog.plugins as plugin (`${plugin.repository} ${plugin.id}`)}
        {@const action = ACTIONS[plugin.state]}
        <li class="flex flex-wrap items-center gap-3 px-4 py-3">
          <div class="min-w-0 flex-1 basis-60 space-y-1">
            <p class="text-sm">
              <span class="font-medium">{plugin.name}</span>
              <span class="text-xs text-muted-foreground">from {plugin.repository_name}</span>
            </p>
            {#if plugin.summary}<p class="text-xs">{plugin.summary}</p>{/if}
            <p class="text-xs text-muted-foreground">{standing(plugin)}</p>
            {#if plugin.newer && plugin.state !== 'unfit'}<p class="text-xs text-muted-foreground">
                {plugin.newer}
              </p>{/if}
          </div>
          {#if action}
            <Button
              size="sm"
              variant={plugin.state === 'update' ? 'default' : 'outline'}
              disabled={busy || reading || !may_change}
              aria-label="{action} {plugin.name}"
              onclick={() => {
                wanted = plugin
                asked = false
              }}>{action}…</Button
            >
          {/if}
        </li>
      {/each}
    </ul>
  {:else if catalog}
    <p class="text-xs text-muted-foreground">
      {catalog.repositories.length ? 'Nothing for VideoForge in them.' : 'No repository added yet.'}
    </p>
  {/if}

  <h3 class="pt-3 font-medium">Repositories</h3>
  {#if catalog?.repositories.length}
    <ul class="divide-y divide-border/60 rounded-xl border bg-card">
      {#each catalog.repositories as repository (repository.url)}
        <li class="flex flex-wrap items-center gap-3 px-4 py-3">
          <div class="min-w-0 flex-1 basis-60 space-y-1">
            <p class="text-sm font-medium break-words">{repository.name}</p>
            <p class="text-xs break-all text-muted-foreground"><code>{repository.url}</code></p>
            {#if repository.problem}
              <p class="text-xs text-destructive" role="alert">{repository.problem}</p>
            {:else}
              <p class="text-xs text-muted-foreground">
                {repository.plugins} plugin{repository.plugins === 1 ? '' : 's'}{repository.token_set
                  ? ', read with a token'
                  : ''}
              </p>
            {/if}
            {#each repository.left_out as problem, i (i)}<p class="text-xs text-warning">Left out: {problem}</p>{/each}
          </div>
          <Button
            size="sm"
            variant="outline"
            disabled={reading || busy || !may_change}
            aria-label="Remove {repository.name}"
            onclick={() =>
              act(() => api.removePluginRepository(repository.url), 'Removed. Its plugins stay installed.')}
            >Remove</Button
          >
        </li>
      {/each}
    </ul>
  {/if}
  <form class="space-y-3 rounded-xl border bg-card p-4" aria-label="Add a repository" onsubmit={add}>
    <p class="text-xs text-muted-foreground">
      Add only a repository whose maker you trust: its plugins run with the same access as VideoForge. Nothing is
      installed or updated until you say so.
    </p>
    <div class="grid gap-3 sm:grid-cols-2">
      <label class="space-y-1 text-sm"
        ><span>Address of its plugins.json</span><Input
          type="url"
          required
          autocomplete="off"
          spellcheck="false"
          placeholder="https://example.com/plugins.json"
          disabled={!may_change}
          bind:value={url}
        /></label
      >
      <label class="space-y-1 text-sm"
        ><span>Token (private repositories)</span><Input
          type="password"
          autocomplete="off"
          aria-describedby="{id}-token"
          disabled={!may_change}
          bind:value={token}
        /></label
      >
    </div>
    <p id="{id}-token" class="text-xs text-muted-foreground">
      The token is kept in the data folder and sent only to this address's host. To change it, add the repository again.
    </p>
    <div class="flex flex-wrap items-center gap-3">
      <Button type="submit" variant="outline" disabled={reading || busy || !may_change}
        >{reading ? 'Reading…' : 'Add repository'}</Button
      >
      <p class="text-xs text-muted-foreground" role="status">{said}</p>
    </div>
    {#if error}<p class="text-xs text-destructive" role="alert">{error}</p>{/if}
  </form>
</div>

<Dialog.Root
  open={!!wanted}
  onOpenChange={(value) => {
    if (!value && !busy) wanted = null
  }}
>
  <Dialog.Content class="max-h-[90dvh] overflow-y-auto sm:max-w-xl" showCloseButton={!busy}>
    {#if wanted}
      <Dialog.Header
        ><Dialog.Title>{ACTIONS[wanted.state] ?? 'Install'} {wanted.name}?</Dialog.Title><Dialog.Description
          >{wanted.installed !== null
            ? `Version ${wanted.installed} becomes ${wanted.version}`
            : `Version ${wanted.version}`}, from {wanted.repository_name}{wanted.author ? `, by ${wanted.author}` : ''}.
          It takes effect when VideoForge starts again.</Dialog.Description
        ></Dialog.Header
      >
      {#if wanted.changes}
        <div class="space-y-1 text-sm">
          <p class="font-medium">What changed{wanted.date ? ` (${wanted.date})` : ''}</p>
          <p class="break-words whitespace-pre-wrap">{wanted.changes}</p>
        </div>
      {/if}
      {#if wanted.homepage}<a class="text-sm underline" href={wanted.homepage} target="_blank" rel="noreferrer"
          >Homepage</a
        >{/if}
      <p class="text-xs text-muted-foreground">
        Its Python code can read and change files and use the network, with the same access as VideoForge.
      </p>
      {#if asked && installError}<p class="text-sm text-destructive" role="alert">{installError}</p>{/if}
      <Dialog.Footer
        ><Button variant="outline" disabled={busy} onclick={() => (wanted = null)}>Cancel</Button><Button
          disabled={busy}
          onclick={async () => {
            if (!wanted) return
            asked = true
            if (await install(wanted)) wanted = null
          }}>{busy ? 'Downloading…' : `${ACTIONS[wanted.state] ?? 'Install'} on restart`}</Button
        ></Dialog.Footer
      >
    {/if}
  </Dialog.Content>
</Dialog.Root>
