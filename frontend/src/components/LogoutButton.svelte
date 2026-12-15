<script lang="ts">
  // Sidebar Log out: only when this browser logged in (Settings > Access). A local address that skips the login
  // has no session to end, so it shows nothing there.
  import LogOutIcon from '@lucide/svelte/icons/log-out'
  import { onMount } from 'svelte'
  import { Button } from '$lib/components/ui/button'
  import { api } from '../lib/api'
  import Tip from './Tip.svelte'

  let { compact = false }: { compact?: boolean } = $props()
  let loggedIn = $state(false)

  onMount(async () => {
    try {
      loggedIn = (await api.authStatus()).logged_in
    } catch {
      // no status, no button
    }
  })

  async function logOut() {
    await api.logout()
    location.reload()
  }
</script>

{#if loggedIn}
  <Tip side="right" class="grid" text={compact ? 'Log out' : undefined}>
    <Button
      variant="ghost"
      size={compact ? 'icon' : 'default'}
      class="text-muted-foreground {compact ? '' : 'justify-start gap-3 px-3'}"
      onclick={logOut}
      aria-label="Log out"
    >
      <LogOutIcon />{#if !compact}Log out{/if}
    </Button>
  </Tip>
{/if}
