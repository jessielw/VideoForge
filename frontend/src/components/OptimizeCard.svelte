<script lang="ts">
  // The Encoder tab's settings optimizer (core/pipeline/optimize.py; x264 and x265): which settings give the smallest
  // video at the CRF search card's target, one changed at a time on the same sample. It runs in the index lane; each
  // try shows as it ends, and Use puts the settings found and their CRF on the job.
  import { toast } from 'svelte-sonner'
  import { api } from '../lib/api'
  import { app } from '../lib/state.svelte'
  import { saves } from '../lib/saves'
  import { duration } from '../lib/format'
  import { goalText, searchGoal as goal } from '../lib/searchGoal.svelte'
  import { QUICK_SAMPLE, type JobDetail, type OptimizeResult } from '../lib/types'
  import CheckIcon from '@lucide/svelte/icons/check'
  import SlidersIcon from '@lucide/svelte/icons/sliders-horizontal'
  import SquareIcon from '@lucide/svelte/icons/square'
  import { Badge } from '$lib/components/ui/badge'
  import { Button } from '$lib/components/ui/button'
  import { Checkbox } from '$lib/components/ui/checkbox'
  import { NativeSelect } from '$lib/components/ui/native-select'
  import Tip from './Tip.svelte'

  let {
    job,
    editable,
    onapply,
  }: { job: JobDetail; editable: boolean; onapply: (options: Record<string, string>, crf: number) => void } = $props()

  const BUDGETS = [
    { value: 12, label: 'Quick, 12 encodes' },
    { value: 24, label: 'Normal, 24 encodes' },
  ] // optimize.BUDGETS

  let budget = $state(BUDGETS[1].value)
  let psy = $state(false)
  let starting = $state(false)
  const live = $derived(app.jobs.find((j) => j.id === job.id)) // live status and progress
  const status = $derived(live?.status ?? job.status)
  const mine = $derived(!!live?.optimizing) // the lane's test encode for the job is this
  const running = $derived(status === 'sampling' && mine)
  const waiting = $derived(!!live?.sample_waiting && mine)
  const error = $derived(live?.optimize_error ?? job.optimize_error)
  const r = $derived(job.optimized)
  const crfMode = $derived(job.spec.encoder.rate_control === 'crf')
  const asked = $derived(goalText({ metric: goal.metric, target: goal.target, also: goal.also }))
  const used = $derived(
    !!r?.options &&
      job.spec.encoder.crf === r.crf &&
      JSON.stringify(job.spec.encoder.options) === JSON.stringify(r.options),
  )

  async function run() {
    starting = true
    try {
      await saves.flush()
      const res = await api.optimize(job.id, goal.percent, goal.metric, goal.target, goal.also, budget, psy)
      if (!res.taken)
        toast.info('No optimizer run', {
          description:
            "The optimizer can't start while the job is queued, running, being indexed or already testing, or before its tracks are read.",
        })
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    } finally {
      starting = false
    }
  }

  function percent(v: number): string {
    return `${(Math.abs(v) * 100).toFixed(1)}%`
  }

  function found(r: OptimizeResult): string {
    return Object.entries(r.changes)
      .map(([name, value]) => `${name} ${value}${r.was[name] ? ` (was ${r.was[name]})` : ''}`)
      .join(', ')
  }
</script>

<section class="space-y-3 rounded-lg border bg-card p-3" aria-label="Settings optimizer">
  <div class="flex flex-wrap items-center gap-2">
    <span class="section-label">Settings optimizer</span>
    {#if r && !r.current && !running}<Badge variant="outline" class="border-warning/40 bg-warning/10 text-warning"
        >settings changed since</Badge
      >{/if}
  </div>
  <p class="text-xs text-muted-foreground">
    Looks for encoder settings that make a smaller video at the CRF search's target. It runs that search, then changes
    one setting at a time, and keeps a change only when it saves 1% or more at that target. The preset and the extra
    arguments stay as they are.
  </p>

  {#if !crfMode}
    <p class="text-xs text-muted-foreground">Set the rate control to CRF to optimize the settings.</p>
  {:else if running || waiting}
    {@const p = live?.progress}
    <div class="flex items-center gap-3 text-xs text-info">
      <div class="h-1.5 flex-1 overflow-hidden rounded bg-muted">
        <div class="h-full bg-info transition-[width]" style="width:{(p?.overall ?? 0) * 100}%"></div>
      </div>
      <span class="readout"
        >{#if !running}{status === 'indexing'
            ? 'Indexing first'
            : status === 'scanning'
              ? 'After the field scan'
              : 'Waiting its turn'}{:else if p}{p.step}{p.fps != null ? ` · ${p.fps.toFixed(1)} fps` : ''}{p.left !=
          null
            ? ` · at most ${duration(p.left)} left`
            : ''}{:else}Starting…{/if}</span
      >
      <Button variant="outline" size="sm" onclick={() => app.stopSample(job.id)}><SquareIcon />Stop</Button>
    </div>
  {:else}
    <div class="flex flex-wrap items-center gap-2">
      <NativeSelect aria-label="How many encodes" bind:value={budget}>
        {#each BUDGETS as b (b.value)}<option value={b.value}>{b.label}</option>{/each}
      </NativeSelect>
      <Tip text={editable ? "Starts from the job's settings as they are now" : `Not while ${status}`}>
        <Button variant="outline" onclick={run} disabled={!editable || starting || !job.plan}>
          <SlidersIcon />{r ? 'Optimize again' : 'Optimize'}
        </Button>
      </Tip>
      <span class="text-xs text-muted-foreground"
        >for {asked}, {goal.percent === QUICK_SAMPLE ? 'Quick sample' : `${goal.percent}% sample`}</span
      >
    </div>
    <label class="flex items-center gap-2 text-sm">
      <Checkbox bind:checked={psy} />Also try psy-rd{job.spec.encoder.encoder === 'x265' ? ', psy-rdoq' : ''} and deblock
    </label>
    {#if psy}
      <p class="text-xs text-warning">
        These keep grain and sharpness. Scores often count that as error, so the optimizer tends to turn them down.
        Compare the picture before you use its settings.
      </p>
    {/if}
  {/if}
  {#if error && !running}<p class="text-xs text-destructive">The last optimizer run failed: {error}</p>{/if}

  {#if r}
    {#if r.done}
      <div class="flex flex-wrap items-center gap-2 text-sm">
        {#if r.options && r.crf != null && r.saving != null}
          {@const options = r.options}
          {@const crf = r.crf}
          <span>
            <strong class="tabular-nums">{percent(r.saving)} smaller</strong> for {goalText(r)}, {r.unseen
              ? "measured on scenes the tries didn't see"
              : 'measured on the sample only'}: {found(r)}, at CRF {crf}.
          </span>
          {#if used}
            <Badge variant="outline">the job's settings</Badge>
          {:else}
            <Tip text={editable ? 'Set these and the CRF on the job' : `Not while ${status}`}>
              <Button size="sm" variant="outline" disabled={!editable} onclick={() => onapply(options, crf)}>
                <CheckIcon />Use these settings
              </Button>
            </Tip>
          {/if}
        {:else if r.saving != null}
          <span>
            Keep your settings: the best found ({found(r)}) {r.checked === false
              ? `doesn't reach ${goalText(r)} on other scenes`
              : `is ${percent(r.saving)} ${r.saving >= 0 ? 'smaller' : 'larger'}${r.unseen ? ' on other scenes' : ''}`}.
          </span>
        {:else}
          <span>Keep your settings: nothing tried saves 1% for {goalText(r)}.</span>
        {/if}
      </div>
    {:else if !running && !waiting}
      <p class="text-xs text-muted-foreground">
        Stopped after {r.variants.length} changes, for {goalText(r)}. The next run reuses them.
      </p>
    {/if}
    {#if r.skipped.length}
      <p class="text-xs text-muted-foreground">Left alone, set in the extra arguments: {r.skipped.join(', ')}.</p>
    {/if}
    {#if r.baseline || r.variants.length}
      <div class="overflow-x-auto">
        <table class="readout w-full text-sm">
          <thead class="text-xs text-muted-foreground">
            <tr class="text-left">
              <th class="py-1 pr-3 font-normal">Change</th>
              <th class="py-1 pr-3 font-normal">
                <Tip text="Against the best so far, both at the target">Size</Tip>
              </th>
              <th class="py-1 pr-3 font-normal">Bitrate</th>
              <th class="py-1 font-normal">
                <Tip text="The sample's encode, against your settings'">Encode time</Tip>
              </th>
            </tr>
          </thead>
          <tbody>
            {#if r.baseline}
              <tr>
                <td class="py-0.5 pr-3">your settings, CRF {r.baseline.crf}</td>
                <td class="py-0.5 pr-3">—</td>
                <td class="py-0.5 pr-3">{Math.round(r.baseline.kbps ?? 0).toLocaleString()} kb/s</td>
                <td class="py-0.5">{duration(r.baseline.seconds)}</td>
              </tr>
            {/if}
            {#each r.variants as v, i (i)}
              <tr class={v.kept ? 'font-medium text-primary' : 'text-muted-foreground'}>
                <td class="py-0.5 pr-3"
                  >{v.label}{#if v.kept}<CheckIcon
                      class="ml-1 inline size-3.5 align-[-2px]"
                      role="img"
                      aria-label="Kept"
                    />{/if}</td
                >
                <td class="py-0.5 pr-3">{percent(v.gain)} {v.gain >= 0 ? 'smaller' : 'larger'}</td>
                <td class="py-0.5 pr-3">{Math.round(v.result.kbps ?? 0).toLocaleString()} kb/s</td>
                <td class="py-0.5">{duration(v.result.seconds)}</td>
              </tr>
            {/each}
          </tbody>
        </table>
      </div>
      <p class="readout text-xs text-muted-foreground">
        {r.frames.toLocaleString()} of {r.total_frames.toLocaleString()} frames ({r.percent
          ? `${r.percent}%`
          : 'Quick'}), {r.encoder}
        · {new Date(r.started).toLocaleString()}
      </p>
    {/if}
  {/if}
</section>
