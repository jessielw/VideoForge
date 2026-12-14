<script lang="ts">
  // Settings > Access: the optional login. One username and password; by default local addresses
  // (this computer and the home network) skip it, the way Sonarr and Radarr do.
  import { onMount } from 'svelte'
  import { toast } from 'svelte-sonner'
  import { Button } from '$lib/components/ui/button'
  import { Input } from '$lib/components/ui/input'
  import { NativeSelect } from '$lib/components/ui/native-select'
  import { api } from '../lib/api'
  import type { AuthMode, AuthStatus } from '../lib/auth.svelte'

  let status = $state<AuthStatus | null>(null)
  let error = $state('')
  let busy = $state(false)
  let username = $state('')
  let password = $state('')
  let mode = $state<AuthMode>('local')

  function show(s: AuthStatus) {
    status = s
    username = s.username ?? ''
    mode = s.mode ?? 'local'
    password = ''
  }

  onMount(async () => {
    try {
      show(await api.authStatus())
    } catch (e) {
      error = e instanceof Error ? e.message : String(e)
    }
  })

  async function save(e: SubmitEvent) {
    e.preventDefault()
    busy = true
    try {
      const was = status?.enabled
      show(await api.saveAuth({ enabled: true, username, password: password || undefined, required: mode }))
      toast.success(was ? 'Login saved' : 'Login turned on')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      busy = false
    }
  }

  async function turnOff() {
    busy = true
    try {
      show(await api.saveAuth({ enabled: false }))
      toast.success('Login turned off')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      busy = false
    }
  }

  async function logOut() {
    await api.logout()
    location.reload()
  }
</script>

<section class="col-span-full max-w-2xl space-y-3">
  <h2 class="font-medium">Login</h2>
  {#if status}
    <p class="text-sm text-muted-foreground">
      It keeps others on your network or the internet out; it isn't meant for putting VideoForge on the open web.
      Without HTTPS (a reverse proxy, or Tailscale) the password crosses the network as plain text.
    </p>
    {#if status.listening_locally}
      <p class="rounded-md border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
        VideoForge only listens on this computer now, so nothing else can reach it. A login matters once it listens on
        the network: the tray's Enable network access, Docker, or <code>--host</code>.
      </p>
    {/if}
    <form class="space-y-3" onsubmit={save}>
      <div class="space-y-1.5">
        <label for="auth-mode" class="text-sm font-medium">Ask for it</label>
        <NativeSelect id="auth-mode" class="max-w-80" bind:value={mode} aria-describedby="auth-mode-help">
          <option value="local">Except from local addresses</option>
          <option value="enabled">From every address</option>
        </NativeSelect>
        <p id="auth-mode-help" class="text-xs text-muted-foreground">
          Local addresses are this computer and private networks (192.168.x.x, 10.x.x.x, 172.16-31.x.x). A request
          through a reverse proxy is never local. This browser {status.local ? 'is' : "isn't"} on a local address.
        </p>
      </div>
      <div class="flex flex-wrap gap-3">
        <div class="min-w-48 flex-1 space-y-1.5">
          <label for="auth-username" class="text-sm font-medium">Username</label>
          <Input id="auth-username" autocomplete="username" required bind:value={username} />
        </div>
        <div class="min-w-48 flex-1 space-y-1.5">
          <label for="auth-password" class="text-sm font-medium">Password</label>
          <Input
            id="auth-password"
            type="password"
            autocomplete="new-password"
            minlength={6}
            required={!status.enabled}
            placeholder={status.enabled ? 'Unchanged' : 'At least 6 characters'}
            bind:value={password}
          />
        </div>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <Button type="submit" disabled={busy}>{status.enabled ? 'Save' : 'Turn on login'}</Button>
        {#if status.enabled}
          <Button variant="outline" disabled={busy} onclick={turnOff}>Turn off login</Button>
          {#if status.logged_in}<Button variant="ghost" onclick={logOut}>Log out</Button>{/if}
        {/if}
      </div>
    </form>
    <p class="text-xs text-muted-foreground">
      Locked out? Close VideoForge, delete <code>auth.json</code> from its data folder, and start it again.
    </p>
  {:else}
    <p class="text-muted-foreground">{error || 'Loading…'}</p>
  {/if}
</section>
