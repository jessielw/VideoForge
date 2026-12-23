<script lang="ts">
  import { onMount, tick } from 'svelte'
  import { ModeWatcher } from 'mode-watcher'
  import LayoutTemplateIcon from '@lucide/svelte/icons/layout-template'
  import ListVideoIcon from '@lucide/svelte/icons/list-video'
  import PanelLeftCloseIcon from '@lucide/svelte/icons/panel-left-close'
  import PanelLeftOpenIcon from '@lucide/svelte/icons/panel-left-open'
  import PlayIcon from '@lucide/svelte/icons/play'
  import PlusIcon from '@lucide/svelte/icons/plus'
  import SettingsIcon from '@lucide/svelte/icons/settings'
  import TerminalIcon from '@lucide/svelte/icons/terminal'
  import WrenchIcon from '@lucide/svelte/icons/wrench'
  import { Badge } from '$lib/components/ui/badge'
  import { Button } from '$lib/components/ui/button'
  import { Toaster } from '$lib/components/ui/sonner'
  import * as Tooltip from '$lib/components/ui/tooltip'
  import KeyboardShortcuts from './components/KeyboardShortcuts.svelte'
  import LoginForm from './components/LoginForm.svelte'
  import LogoutButton from './components/LogoutButton.svelte'
  import PluginUpdateNotice from './components/PluginUpdateNotice.svelte'
  import StalePluginPresets from './components/StalePluginPresets.svelte'
  import ThemeToggle from './components/ThemeToggle.svelte'
  import Tip from './components/Tip.svelte'
  import { onWindowPaste } from './lib/incoming.svelte'
  import { installDrops } from './lib/dropPaths.svelte'
  import { router, type Page } from './lib/router.svelte'
  import { layout } from './lib/layout.svelte'
  import { app } from './lib/state.svelte'
  import { login } from './lib/auth.svelte'
  import NewJobs from './pages/NewJobs.svelte'
  import Queue from './pages/Queue.svelte'
  import Log from './pages/Log.svelte'
  import Settings from './pages/Settings.svelte'
  import Templates from './pages/Templates.svelte'
  import Tools from './pages/Tools.svelte'
  import Macros from './pages/Macros.svelte'

  const NAV: { page: Page; label: string; icon: typeof PlusIcon }[] = [
    { page: 'new', label: 'New jobs', icon: PlusIcon },
    { page: 'queue', label: 'Queue', icon: ListVideoIcon },
    { page: 'templates', label: 'Templates', icon: LayoutTemplateIcon },
    { page: 'tools', label: 'Tools', icon: WrenchIcon },
    { page: 'log', label: 'Log', icon: TerminalIcon },
    { page: 'settings', label: 'Settings', icon: SettingsIcon },
  ]

  onMount(() => {
    installDrops()
    void app.start()
  })

  // A page change: focus that was on the old page (gone with it, so on <body>) goes to the new page's heading, or to
  // <main> on a page without one. Focus elsewhere, such as on the side menu, stays.
  let main = $state<HTMLElement>()
  let shownPage = router.page
  $effect(() => {
    const page = router.page
    if (page === shownPage) return
    shownPage = page
    void tick().then(() => {
      if (document.activeElement && document.activeElement !== document.body) return
      const heading = main?.querySelector<HTMLElement>('h1')
      heading?.focus()
      if (!heading || document.activeElement !== heading) main?.focus() // none, or hidden (Templates' editor, narrow)
    })
  })

  // A narrow window with a job open collapses the menu too. Expand opens it for now (not remembered);
  // that ends when the job closes or the window widens.
  const cramped = $derived(layout.narrow && layout.jobOpen)
  let menuOpened = $state(false)
  $effect(() => {
    if (!cramped) menuOpened = false
  })
  const navCollapsed = $derived(layout.compact || (cramped ? !menuOpened : layout.navCollapsed))
  // While cramped the remembered choice is left alone: Expand and Collapse only open and close it for now.
  function toggleMenu() {
    if (cramped) menuOpened = navCollapsed
    else layout.navCollapsed = !navCollapsed
  }
  const activeCount = $derived(app.queue.active_ids?.length ?? (app.queue.current ? 1 : 0))
  const running = $derived(app.jobs.find((j) => j.id === app.queue.current))

  // The tab's title follows the running job, so a background tab shows how far the queue is.
  $effect(() => {
    if (!activeCount) {
      document.title = 'VideoForge'
      return
    }
    const pct = running?.progress ? `job ${Math.floor(running.progress.overall * 100)}% · ` : ''
    document.title = `${app.queue.paused ? 'Paused · ' : ''}${activeCount} active · ${pct}${running?.name ?? 'Queue'} · VideoForge`
  })
</script>

<svelte:window onpaste={onWindowPaste} />
<ModeWatcher defaultMode="system" modeStorageKey="videoforge.mode" />
<Toaster richColors closeButton position="bottom-right" />

{#if login.needed}
  <LoginForm />
{:else if app.stopped}
  <div
    class="fixed inset-0 z-50 flex flex-col items-center justify-center gap-3 bg-background p-6 text-center"
    role="alert"
  >
    <img src="/favicon.svg" alt="" class="size-12" />
    <h1 class="text-xl font-semibold">VideoForge has stopped</h1>
    <p class="text-sm text-muted-foreground">
      Start it again with <code>videoforge serve</code>, then reload this page.
    </p>
  </div>
{/if}

<Tooltip.Provider delayDuration={400}>
  <div class="flex h-full">
    <!-- A button, not an #main link: the hash is the router's. -->
    <button
      type="button"
      class="sr-only rounded-md bg-background px-3 py-2 text-sm font-medium shadow ring-2 ring-ring focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50"
      onclick={() => document.getElementById('main')?.focus()}>Skip to main content</button
    >
    <nav
      class="flex {navCollapsed ? 'w-14' : 'w-48'} shrink-0 flex-col overflow-y-auto border-r bg-card"
      aria-label="Main navigation"
    >
      <div class="flex items-center gap-2 py-4 {navCollapsed ? 'justify-center' : 'px-5'}">
        <Tip side="right" class="shrink-0" text={app.version ? `VideoForge ${app.version}` : undefined}>
          <img src="/favicon.svg" alt="" class="size-6" />
        </Tip>
        {#if !navCollapsed}
          <!-- the version under the name: any version, in any font, leaves the logo its size -->
          <div class="flex min-w-0 flex-col leading-tight">
            <span class="text-base font-semibold">VideoForge</span>
            {#if app.version}<span class="truncate text-xs text-muted-foreground tabular-nums">{app.version}</span>{/if}
          </div>
        {/if}
      </div>
      <div class="flex flex-col gap-0.5 px-2">
        {#each NAV as item (item.page)}
          {@const count = item.page === 'queue' ? app.jobs.length : 0}
          {@const counted = count === 1 ? 'job' : 'jobs'}
          <Tip side="right" class="grid" text={navCollapsed ? item.label : undefined}>
            <Button
              variant="ghost"
              class="relative justify-start gap-3 {navCollapsed ? 'justify-center px-0' : 'px-3'}
            {router.page === item.page
                ? 'bg-primary/15 text-foreground hover:bg-primary/20 hover:text-foreground [&_svg]:text-primary'
                : 'text-muted-foreground'}"
              aria-current={router.page === item.page ? 'page' : undefined}
              aria-label={navCollapsed ? `${item.label}${count ? ` ${count} ${counted}` : ''}` : undefined}
              onclick={() => router.go(item.page)}
            >
              <item.icon class="size-[18px]" />
              {#if !navCollapsed}{item.label}{/if}
              {#if count}
                <Badge
                  variant="secondary"
                  class="tabular-nums {navCollapsed
                    ? 'absolute -top-1 -right-1 h-4 px-1 py-0 text-xs leading-none'
                    : 'ml-auto'}">{count}<span class="sr-only">{` ${counted}`}</span></Badge
                >
              {/if}
            </Button>
          </Tip>
        {/each}
      </div>

      <div class="mt-auto flex flex-col gap-0.5 px-2 pb-1 {navCollapsed ? 'items-center' : ''}">
        <KeyboardShortcuts compact={navCollapsed} />
        <ThemeToggle compact={navCollapsed} />
        <LogoutButton compact={navCollapsed} />
        <Tip side="right" class="grid max-lg:hidden" text={navCollapsed ? 'Expand the menu' : 'Collapse the menu'}>
          <Button
            variant="ghost"
            size={navCollapsed ? 'icon' : 'default'}
            class="text-muted-foreground {navCollapsed ? '' : 'justify-start gap-3 px-3'}"
            onclick={toggleMenu}
            aria-label={navCollapsed ? 'Expand the menu' : 'Collapse the menu'}
          >
            {#if navCollapsed}<PanelLeftOpenIcon />{:else}<PanelLeftCloseIcon />Collapse{/if}
          </Button>
        </Tip>
      </div>
      {#if navCollapsed}
        <div
          class="flex h-(--bar-h) shrink-0 flex-col items-center justify-center gap-1 overflow-hidden border-t text-xs"
        >
          {#if running}
            <Tip
              side="right"
              class="text-info"
              text="Running {running.name}{running.progress ? `: ${running.progress.step}` : ''}"
              >{#if activeCount > 1}{activeCount} active{:else if running.progress}{Math.round(
                  running.progress.overall * 100,
                ) + '%'}{:else}<PlayIcon class="size-3" aria-hidden="true" />{/if}</Tip
            >
          {/if}
          <Tip
            side="right"
            class={app.connected ? 'text-success' : 'text-destructive'}
            text={app.connected ? 'Connected' : 'Reconnecting…'}>●</Tip
          >
        </div>
      {:else}
        <div class="h-(--bar-h) shrink-0 space-y-1 overflow-y-auto border-t px-5 py-1.5 text-xs text-muted-foreground">
          {#if running}
            <Tip class="block truncate text-info" text={running.name}
              ><PlayIcon class="mr-1 inline size-3 align-[-1px]" aria-hidden="true" />{activeCount} active · {running.name}</Tip
            >
            {#if running.progress}
              <div class="h-1.5 overflow-hidden rounded bg-muted">
                <div class="h-full bg-info" style="width: {running.progress.overall * 100}%"></div>
              </div>
              <div class="truncate">{running.progress.step}</div>
            {/if}
          {:else}
            <div>{app.queue.queued ? `${app.queue.queued} queued` : 'Idle'}</div>
          {/if}
          {#if app.queue.indexing || app.queue.index_queued}
            {@const held = app.queue.index_held ?? 0}
            {@const left = (app.queue.indexing ? 1 : 0) + app.queue.index_queued - held}
            {#if left}<div class="truncate text-info">Indexing {left} job{left > 1 ? 's' : ''}</div>{/if}
            {#if held}
              <Tip
                class="block truncate text-muted-foreground"
                text="An encode is reading their disk. Indexing waits for it (Settings › Queue & indexing › Wait while an encode reads the same disk), or for files and encoder slots in use."
              >
                {held} to index after the encode
              </Tip>
            {/if}
          {/if}
          {#if app.queue.sampling}<div class="truncate text-info">Test encode</div>{/if}
          <div class={app.connected ? 'text-success' : 'text-destructive'}>
            {app.connected ? '● connected' : '● reconnecting…'}
          </div>
        </div>
      {/if}
    </nav>

    <main bind:this={main} id="main" tabindex="-1" class="flex min-w-0 flex-1 flex-col overflow-hidden outline-none">
      {#if app.connectionError}
        <div class="m-6 shrink-0 rounded-lg border border-destructive/50 bg-destructive/10 p-4 text-destructive">
          Couldn't reach the VideoForge server: {app.connectionError}
          <Button class="ml-3" variant="outline" disabled={app.connection === 'retrying'} onclick={() => app.start()}
            >Retry now</Button
          >
        </div>
      {/if}
      <PluginUpdateNotice />
      <StalePluginPresets />
      <!-- The pages fill what the notices above leave. -->
      <div class="min-h-0 flex-1">
        {#if router.page === 'new'}
          <NewJobs />
        {:else if router.page === 'queue'}
          <Queue />
        {:else if router.page === 'templates'}
          <Templates />
        {:else if router.page === 'tools'}
          <Tools />
        {:else if router.page === 'settings'}
          <Settings />
        {:else if router.page === 'macros'}
          <Macros />
        {:else}
          <Log />
        {/if}
      </div>
    </main>
  </div>
</Tooltip.Provider>
