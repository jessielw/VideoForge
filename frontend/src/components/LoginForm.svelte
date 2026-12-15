<script lang="ts">
  // Shown over the app when the server asks this browser to log in (Settings > Access).
  import { Button } from '$lib/components/ui/button'
  import { Input } from '$lib/components/ui/input'
  import * as Tooltip from '$lib/components/ui/tooltip'
  import { api } from '../lib/api'
  import ThemeToggle from './ThemeToggle.svelte'

  let username = $state('')
  let password = $state('')
  let error = $state('')
  let busy = $state(false)

  async function submit(e: SubmitEvent) {
    e.preventDefault()
    busy = true
    error = ''
    try {
      await api.login(username, password)
      location.reload() // start over with the session: every list and the event socket
    } catch (err) {
      error = err instanceof Error ? err.message : String(err)
      password = ''
      busy = false
    }
  }
</script>

<div class="fixed inset-0 z-50 flex items-center justify-center bg-background p-6">
  <!-- The app's own provider sits below this screen, so the toggle's tooltip brings one. -->
  <Tooltip.Provider delayDuration={400}>
    <div class="absolute top-3 right-3"><ThemeToggle compact /></div>
  </Tooltip.Provider>
  <form class="w-full max-w-xs space-y-4" onsubmit={submit} aria-labelledby="login-heading">
    <div class="flex flex-col items-center gap-2 text-center">
      <img src="/favicon.svg" alt="" class="size-12" />
      <h1 id="login-heading" class="text-xl font-semibold">VideoForge</h1>
      <p class="text-sm text-muted-foreground">Log in to continue.</p>
    </div>
    <div class="space-y-1.5">
      <label for="login-username" class="text-sm font-medium">Username</label>
      <!-- svelte-ignore a11y_autofocus -->
      <Input id="login-username" autocomplete="username" autofocus required bind:value={username} />
    </div>
    <div class="space-y-1.5">
      <label for="login-password" class="text-sm font-medium">Password</label>
      <Input id="login-password" type="password" autocomplete="current-password" required bind:value={password} />
    </div>
    {#if error}<p class="text-sm text-destructive" role="alert">{error}</p>{/if}
    <Button type="submit" class="w-full" disabled={busy}>{busy ? 'Logging in…' : 'Log in'}</Button>
  </form>
</div>
