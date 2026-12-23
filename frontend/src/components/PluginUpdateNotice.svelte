<script lang="ts">
  import { onMount } from 'svelte'
  import { Button } from '$lib/components/ui/button'
  import { pluginUpdates } from '../lib/pluginUpdates.svelte'
  import { router } from '../lib/router.svelte'
  import { openSettings } from '../lib/settingsLink'

  // The app-wide notice that a plugin or rule set from a repository has a newer version. Nothing is installed by
  // itself: it leads to the list. Dismissing hides it until there is another version.
  const DISMISS_KEY = 'videoforge.pluginUpdates'
  const HOUR = 60 * 60 * 1000
  let dismissed = $state(readDismissed())

  function readDismissed(): string {
    try {
      return localStorage.getItem(DISMISS_KEY) ?? ''
    } catch {
      return '' // storage blocked: the notice shows every time
    }
  }

  const updates = $derived(pluginUpdates.found)
  const signature = $derived(
    updates
      .map((p) => `${p.id}:${p.version}`)
      .sort()
      .join('|'),
  )
  const visible = $derived(updates.length > 0 && signature !== dismissed && router.page !== 'settings')

  onMount(() => {
    void pluginUpdates.look()
    const timer = setInterval(() => pluginUpdates.look(), HOUR)
    return () => clearInterval(timer)
  })

  function dismiss() {
    dismissed = signature
    try {
      localStorage.setItem(DISMISS_KEY, signature)
    } catch {
      /* storage blocked: hidden until the page reloads */
    }
  }
</script>

{#if visible}
  <div
    class="mx-6 mt-4 flex shrink-0 flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-info/50 bg-info/10 px-4 py-3 text-sm"
    role="status"
  >
    <p class="min-w-0 flex-1">
      {updates.length === 1 ? 'Plugin update' : `${updates.length} plugin updates`}:
      {#each updates as plugin, i (plugin.id)}{i ? ', ' : ''}<span class="font-medium">{plugin.name}</span>
        {plugin.version}{/each}
    </p>
    <Button size="sm" variant="outline" onclick={() => openSettings('plugins', 'plugin-catalog')}>Review</Button>
    <Button size="sm" variant="ghost" onclick={dismiss}>Dismiss</Button>
  </div>
{/if}
