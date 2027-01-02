<script lang="ts">
  // The job's Optimizer tab: every encode of its settings optimizer (core/pipeline/optimize.py), as they end, with its
  // scores, its size and why a change was kept or not. Use puts one's settings and CRF on the job. After umbrarum's
  // results tab (EncodeOptimizer).
  import { app } from '../lib/state.svelte'
  import { duration } from '../lib/format'
  import { goalText } from '../lib/searchGoal.svelte'
  import { overSource, tryName, tryReason, tryRows, type Order } from '../lib/optimizerTries'
  import type { JobDetail } from '../lib/types'
  import { Badge } from '$lib/components/ui/badge'
  import { Button } from '$lib/components/ui/button'
  import { NativeSelect } from '$lib/components/ui/native-select'
  import SquareIcon from '@lucide/svelte/icons/square'
  import Tip from './Tip.svelte'

  let {
    job,
    editable,
    onapply,
    onencoder,
  }: {
    job: JobDetail
    editable: boolean
    onapply: (options: Record<string, string>, crf: number) => void
    onencoder: () => void
  } = $props()

  let order = $state<Order>('tried')
  const live = $derived(app.jobs.find((j) => j.id === job.id))
  const running = $derived((live?.status ?? job.status) === 'sampling' && !!live?.optimizing)
  const r = $derived(job.optimized)
  const rows = $derived(r ? tryRows(r, order) : [])
  const withCvvdp = $derived(rows.some((m) => m.result.cvvdp != null))
  const withXpsnr = $derived(rows.some((m) => m.result.xpsnr != null))
  const withGrain = $derived(rows.some((m) => m.grain != null))
  const sourceBytes = $derived(job.tracks?.video?.size_bytes)
  const over = $derived(r?.done ? overSource((r.options ? r.winner : r.baseline)?.estimate_mb, sourceBytes) : '')

  const score = (v: number | null | undefined, digits: number) => (v == null ? '—' : v.toFixed(digits))
  const settings = (options: Record<string, string>) =>
    Object.entries(options)
      .map(([name, value]) => (value ? `${name} ${value}` : name))
      .join(', ')
  const used = (options: Record<string, string>, crf: number) =>
    job.spec.encoder.crf === crf && JSON.stringify(job.spec.encoder.options) === JSON.stringify(options)
</script>

<section class="max-w-6xl space-y-4" aria-labelledby="optimizer-tries">
  <div class="flex flex-wrap items-center gap-x-3 gap-y-2">
    <h2 id="optimizer-tries" class="font-medium">Settings optimizer</h2>
    {#if r && !r.current && !running}<Badge variant="outline" class="border-warning/40 bg-warning/10 text-warning"
        >settings changed since</Badge
      >{/if}
    {#if r}<span class="text-sm text-muted-foreground">{goalText(r)}</span>{/if}
    <Button variant="outline" size="sm" class="ml-auto" onclick={onencoder}>Back to Encoder</Button>
  </div>

  {#if running}
    {@const p = live?.progress}
    <div class="flex items-center gap-3 text-xs text-info">
      <div class="h-1.5 flex-1 overflow-hidden rounded bg-muted">
        <div class="h-full bg-info transition-[width]" style="width:{(p?.overall ?? 0) * 100}%"></div>
      </div>
      <span class="readout">{p?.step ?? 'Starting…'}</span>
      <Button variant="outline" size="sm" onclick={() => app.stopSample(job.id)}><SquareIcon />Stop</Button>
    </div>
  {/if}
  {#if over}<p class="text-sm text-warning">{over} A lower target makes it smaller.</p>{/if}

  {#if r && rows.length}
    <label class="flex flex-wrap items-center gap-2 text-sm">
      <span class="text-muted-foreground">Show</span>
      <NativeSelect value={order} onchange={(e) => (order = e.currentTarget.value as Order)}>
        <option value="tried">in the order tried</option>
        <option value="size">the smallest that reach the target first</option>
      </NativeSelect>
    </label>
    <!-- svelte-ignore a11y_no_noninteractive_tabindex (a keyboard has to be able to scroll it) -->
    <div
      class="max-h-[70vh] overflow-auto rounded-lg border focus-visible:outline-2 focus-visible:outline-ring"
      tabindex="0"
      role="region"
      aria-label="Every encode tried"
    >
      <table class="readout w-full border-separate border-spacing-0 bg-card text-left text-sm">
        <thead class="sticky top-0 z-2 bg-card text-xs text-muted-foreground">
          <tr class="[&>th]:border-b [&>th]:px-3 [&>th]:py-2 [&>th]:font-normal [&>th]:whitespace-nowrap">
            <th scope="col" class="bg-card @2xl/job-tab:sticky @2xl/job-tab:left-0">Try</th>
            <th scope="col">Target</th>
            {#if withCvvdp}<th scope="col">CVVDP<br />worst block</th>{/if}
            <th scope="col">SSIMULACRA2<br />worst 5%</th>
            {#if withXpsnr}<th scope="col">XPSNR</th>{/if}
            <th scope="col">Bitrate<br />whole video</th>
            {#if withGrain}<th scope="col">Grain</th>{/if}
            <th scope="col">Encode time</th>
          </tr>
        </thead>
        <tbody>
          {#each rows as m (m.number)}
            {@const reason = tryReason(m, r)}
            <tr class="align-top [&>*]:border-b [&>*]:px-3 [&>*]:py-2">
              <th scope="row" class="z-1 min-w-36 bg-card font-normal @2xl/job-tab:sticky @2xl/job-tab:left-0">
                <span class={m.decision === 'kept' ? 'font-medium text-primary' : 'font-medium'}>{tryName(m)}</span>
                <span class="whitespace-nowrap">CRF {m.result.crf}</span>
                {#if m.check}<span class="block text-xs text-muted-foreground">on other scenes</span>{/if}
                {#if Object.keys(m.options).length}
                  <details class="text-xs text-muted-foreground">
                    <summary class="cursor-pointer">Settings</summary>
                    <span class="block max-w-56 break-words">{settings(m.options)}</span>
                  </details>
                {/if}
              </th>
              <td class="min-w-44">
                <span class={m.passed ? 'text-success' : 'text-destructive'}>{m.passed ? 'Reached' : 'Missed'}</span>
                {#if reason}<span class="block text-xs text-muted-foreground">{reason}</span>{/if}
                {#if m.passed && !m.check}
                  <span class="block text-xs {m.unseen === false ? 'text-destructive' : 'text-muted-foreground'}"
                    >{m.unseen == null
                      ? 'not checked on other scenes'
                      : m.unseen
                        ? 'holds on other scenes'
                        : 'misses it on other scenes'}</span
                  >
                {/if}
                <div class="pt-1 empty:hidden">
                  {#if used(m.options, m.result.crf)}
                    <Badge variant="outline">the job's settings</Badge>
                  {:else if m.passed && !m.check && m.unseen !== false}
                    <Tip text={editable ? 'Set these and the CRF on the job' : 'Not while the job is busy'}>
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={!editable}
                        aria-label="Use these settings: {tryName(m)}, CRF {m.result.crf}"
                        onclick={() => onapply(m.options, m.result.crf)}>Use</Button
                      >
                    </Tip>
                  {/if}
                </div>
              </td>
              {#if withCvvdp}
                <td>
                  {score(m.result.cvvdp, 3)}<span class="block text-xs text-muted-foreground"
                    >{score(m.result.cvvdp_worst, 3)}</span
                  >
                </td>
              {/if}
              <td>
                {score(m.result.ssimulacra2, 2)}<span class="block text-xs text-muted-foreground"
                  >{score(m.result.ssimulacra2_p5, 2)}</span
                >
              </td>
              {#if withXpsnr}<td class="whitespace-nowrap">{score(m.result.xpsnr, 2)} dB</td>{/if}
              <td class="whitespace-nowrap">
                {m.result.kbps == null ? '—' : `${Math.round(m.result.kbps).toLocaleString()} kb/s`}
                {#if m.result.estimate_mb != null}
                  <span
                    class="block text-xs {overSource(m.result.estimate_mb, sourceBytes)
                      ? 'text-warning'
                      : 'text-muted-foreground'}"
                    >{(m.result.estimate_mb / 1000).toFixed(2)} GB{sourceBytes
                      ? `, ${Math.round((100 * m.result.estimate_mb * 1e6) / sourceBytes)}% of the source`
                      : ''}</span
                  >
                {/if}
              </td>
              {#if withGrain}<td>{m.grain == null ? '—' : `${Math.round(100 * m.grain)}%`}</td>{/if}
              <td class="whitespace-nowrap">{duration(m.result.seconds)}</td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
    <p class="text-xs text-muted-foreground">
      Scores and bitrates are each encode's own. "Smaller" and "larger" compare a change with the best so far at the
      same score, so they can differ from the bitrates.{withGrain ? ' Grain is next to what your settings keep.' : ''}
    </p>
  {:else}
    <p class="text-sm text-muted-foreground">
      {running
        ? 'The first encode shows here when it ends.'
        : 'No run to show. Start one on the Encoder tab; a run from an older version lists its changes there.'}
    </p>
  {/if}
</section>
