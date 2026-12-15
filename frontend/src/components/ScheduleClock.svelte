<script lang="ts">
  // The time now, ticking, in the Start at popover. Start at follows this browser's clock; Start when idle's
  // hours follow the computer VideoForge runs on, so that one shows too when it differs (another time zone,
  // a Docker container without TZ, or a clock that's off).
  import { onMount } from 'svelte'
  import { api } from '../lib/api'

  let now = $state(Date.now())
  let server = $state<{ skew: number; offset: number; zone: string } | null>(null)

  onMount(() => {
    const asked = Date.now()
    api
      .clock()
      .then((c) => {
        const at = (asked + Date.now()) / 2 // the middle of the request's round trip
        server = { skew: c.now * 1000 - at, offset: c.utc_offset, zone: c.zone }
      })
      .catch(() => {
        /* only this browser's time shows */
      })
    const timer = setInterval(() => (now = Date.now()), 1000)
    return () => clearInterval(timer)
  })

  const time = { hour: '2-digit', minute: '2-digit', second: '2-digit' } as const
  const browserOffset = $derived(-new Date(now).getTimezoneOffset())
  const differs = $derived(server !== null && (server.offset !== browserOffset || Math.abs(server.skew) > 60_000))
  function utc(minutes: number): string {
    const sign = minutes < 0 ? '−' : '+'
    const m = Math.abs(minutes)
    return `UTC${sign}${Math.floor(m / 60)}${m % 60 ? `:${String(m % 60).padStart(2, '0')}` : ''}`
  }
  // the server's wall clock: its "now" shifted to its offset, read as UTC
  const serverTime = $derived(
    server
      ? new Date(now + server.skew + server.offset * 60_000).toLocaleTimeString([], { ...time, timeZone: 'UTC' })
      : '',
  )
</script>

<div class="space-y-1 rounded-md border bg-muted/40 px-3 py-2 text-xs">
  <div class="flex items-baseline justify-between gap-2">
    <span class="text-muted-foreground">Your time</span>
    <span class="font-medium tabular-nums">
      {new Date(now).toLocaleTimeString([], time)}
      <span class="font-normal text-muted-foreground">{utc(browserOffset)}</span>
    </span>
  </div>
  {#if differs && server}
    <div class="flex items-baseline justify-between gap-2">
      <span class="text-muted-foreground">VideoForge's computer</span>
      <span class="font-medium tabular-nums">
        {serverTime}
        <span class="font-normal text-muted-foreground">{utc(server.offset)}</span>
      </span>
    </div>
    <p class="text-muted-foreground">
      Start at uses your time. Start when idle's hours use VideoForge's computer's time{server.zone
        ? ` (${server.zone})`
        : ''}.
    </p>
  {/if}
</div>
