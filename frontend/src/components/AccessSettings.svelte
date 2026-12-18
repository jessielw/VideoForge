<script lang="ts">
  import { copyText } from '../lib/clipboard'
  // Settings > Access: the optional login. One username and password; by default local addresses
  // (this computer and the home network) skip it, the way Sonarr and Radarr do.
  import { onMount } from 'svelte'
  import { toast } from 'svelte-sonner'
  import { Button } from '$lib/components/ui/button'
  import { Checkbox } from '$lib/components/ui/checkbox'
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
  let trustCgnat = $state(false)

  function show(s: AuthStatus) {
    status = s
    username = s.username ?? ''
    mode = s.mode ?? 'local'
    trustCgnat = s.trust_cgnat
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
      show(
        await api.saveAuth({
          enabled: true,
          username,
          password: password || undefined,
          required: mode,
          trust_cgnat: trustCgnat,
        }),
      )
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

  async function newKey() {
    busy = true
    try {
      show(await api.newApiKey())
      toast.success('New API key made', { description: 'The old one no longer works.' })
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      busy = false
    }
  }

  async function copyKey() {
    if (!status?.api_key) return
    try {
      await copyText(status.api_key)
      toast.success('API key copied')
    } catch {
      toast.error("Couldn't copy: select the key and copy it yourself")
    }
  }

  const example = $derived(
    status?.api_key ? `curl -X POST -H "X-Api-Key: ${status.api_key}" ${location.origin}/api/queue/start` : '',
  )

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
      {#if mode === 'local'}
        <label class="flex items-start gap-3 text-sm">
          <Checkbox
            class="mt-0.5"
            checked={trustCgnat}
            onCheckedChange={(v) => (trustCgnat = v === true)}
            aria-labelledby="auth-cgnat"
            aria-describedby="auth-cgnat-help"
          />
          <span>
            <span id="auth-cgnat">Count VPN addresses (100.64.x.x) as local</span>
            <span id="auth-cgnat-help" class="block text-xs text-muted-foreground">
              100.64.0.0/10, the range Tailscale, Headscale and NetBird give your devices. Some internet providers use
              the same range for their customers, so leave it off unless you use one of these. WireGuard and ZeroTier
              usually use private addresses, which already count as local.
            </span>
          </span>
        </label>
      {/if}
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
          {#if status.logged_in}<Button variant="outline" onclick={logOut}>Log out</Button>{/if}
        {/if}
      </div>
    </form>
    {#if status.enabled && status.api_key}
      <div class="space-y-2 border-t pt-4">
        <h3 class="text-sm font-medium">API key</h3>
        <p class="text-xs text-muted-foreground">
          Lets an app or script start, stop, pause and resume the queue without the login: a Stream Deck button, Home
          Assistant, a scheduled task. It reaches the queue's controls and state only, not your files, jobs or settings.
          Send it in an <code>X-Api-Key</code> header, or as <code>?apikey=</code> for an app that can only call a URL.
        </p>
        <div class="flex flex-wrap items-center gap-2">
          <Input
            class="max-w-80 min-w-48 flex-1 font-mono text-xs"
            readonly
            aria-label="API key"
            value={status.api_key}
            onfocus={(e) => e.currentTarget.select()}
          />
          <Button variant="outline" onclick={copyKey}>Copy</Button>
          <Button variant="outline" disabled={busy} onclick={newKey}>New key</Button>
        </div>
        <code class="block rounded-md bg-muted/40 px-3 py-2 font-mono text-xs break-all">{example}</code>
      </div>
    {/if}
    <p class="text-xs text-muted-foreground">
      Locked out? Close VideoForge, delete <code>auth.json</code> from its data folder, and start it again.
    </p>
  {:else}
    <p class="text-muted-foreground">{error || 'Loading…'}</p>
  {/if}
</section>
