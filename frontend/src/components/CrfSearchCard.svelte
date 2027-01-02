<script lang="ts">
  // The Encoder tab's CRF search (core/pipeline/crfsearch.py): the test encode (SampleCard) at several CRFs, each
  // scored against the encoder's input, for the highest CRF whose score still reaches a target. It runs in the
  // index lane like the test encode; each try shows as it ends, and Use puts the CRF found on the job. What it
  // looks for is lib/searchGoal's, which the settings optimizer (OptimizeCard) uses too.
  import { toast } from 'svelte-sonner'
  import { api } from '../lib/api'
  import { app } from '../lib/state.svelte'
  import { saves } from '../lib/saves'
  import { duration } from '../lib/format'
  import { overSource } from '../lib/optimizerTries'
  import { goalText, LIMITS, reaches, searchGoal as goal, TUNE } from '../lib/searchGoal.svelte'
  import { QUICK_SAMPLE, SAMPLE_PERCENTS, type JobDetail, type SearchMetric, type SearchTry } from '../lib/types'
  import CheckIcon from '@lucide/svelte/icons/check'
  import CrosshairIcon from '@lucide/svelte/icons/crosshair'
  import SquareIcon from '@lucide/svelte/icons/square'
  import { Badge } from '$lib/components/ui/badge'
  import { Button } from '$lib/components/ui/button'
  import { Checkbox } from '$lib/components/ui/checkbox'
  import { Input } from '$lib/components/ui/input'
  import { NativeSelect } from '$lib/components/ui/native-select'
  import FineTune from './FineTune.svelte'
  import Tip from './Tip.svelte'

  let { job, editable, onapply }: { job: JobDetail; editable: boolean; onapply: (crf: number) => void } = $props()

  const MAX_TRIES = 8 // crfsearch.MAX_TRIES

  let starting = $state(false)
  $effect(() => goal.findGpu())
  const live = $derived(app.jobs.find((j) => j.id === job.id)) // live status and progress
  const status = $derived(live?.status ?? job.status)
  const mine = $derived(!!live?.searching) // the lane's test encode for the job is this search
  const searching = $derived(status === 'sampling' && mine)
  const waiting = $derived(!!live?.sample_waiting && mine)
  const error = $derived(live?.search_error ?? job.search_error)
  const r = $derived(job.search)
  const crfMode = $derived(job.spec.encoder.rate_control === 'crf')
  const tries = $derived(r ? r.tries.toSorted((a, b) => a.crf - b.crf) : [])

  const withCvvdp = $derived(tries.some((t) => t.cvvdp != null))
  const withXpsnr = $derived(tries.some((t) => t.xpsnr != null))
  const checks = $derived(r?.checks ?? [])
  const best = $derived(Math.max(...tries.filter(passes).map((t) => t.crf))) // before the check
  const target = $derived(r ? goalText(r) : '')
  const over = $derived(overSource(r?.tries.find((t) => t.crf === best)?.estimate_mb, job.tracks?.video?.size_bytes))

  async function run() {
    starting = true
    try {
      await saves.flush()
      const res = await api.search(job.id, goal.asked)
      if (!res.taken)
        toast.info('No CRF search', {
          description:
            "A CRF search can't start while the job is queued, running, being indexed or already testing, or before its tracks are read.",
        })
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    } finally {
      starting = false
    }
  }

  function score(v: number | null | undefined, unit = '', digits = 1): string {
    return v == null ? '—' : `${v.toFixed(digits)}${unit}`
  }

  function size(mb: number | null): string {
    if (mb == null) return '—'
    return mb >= 1000 ? `${(mb / 1000).toFixed(2)} GB` : `${mb.toFixed(0)} MB`
  }

  function passes(t: SearchTry): boolean {
    return !!r && reaches(t, r)
  }
</script>

<section class="space-y-3 rounded-lg border bg-card p-3" aria-label="CRF search">
  <div class="flex flex-wrap items-center gap-2">
    <span class="section-label">CRF search</span>
    {#if r && !r.current && !searching}<Badge variant="outline" class="border-warning/40 bg-warning/10 text-warning"
        >settings changed since</Badge
      >{/if}
  </div>
  <p class="text-xs text-muted-foreground">
    Finds the highest CRF that still reaches the target score. It encodes the test encode's sample at several CRFs,
    starting at the job's CRF, and scores each against the encoder's input, for up to {MAX_TRIES} tries. {goal.tune
      .verify
      ? 'Then it checks the CRF found on other scenes, and goes lower if they need it.'
      : ''} CRFs already encoded are reused.
  </p>

  {#if !crfMode}
    <p class="text-xs text-muted-foreground">Set the rate control to CRF to search for one.</p>
  {:else if searching || waiting}
    {@const p = live?.progress}
    <div class="flex items-center gap-3 text-xs text-info">
      <div class="h-1.5 flex-1 overflow-hidden rounded bg-muted">
        <div class="h-full bg-info transition-[width]" style="width:{(p?.overall ?? 0) * 100}%"></div>
      </div>
      <span class="readout"
        >{#if !searching}{status === 'indexing'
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
      <NativeSelect
        aria-label="Score to reach"
        value={goal.metric}
        onchange={(e) => goal.setMetric(e.currentTarget.value as SearchMetric)}
      >
        {#each goal.offered as m (m.value)}<option value={m.value}>{m.label}</option>{/each}
      </NativeSelect>
      <span class="text-sm text-muted-foreground">≥</span>
      <Input
        class="w-20"
        type="number"
        aria-label="Target score"
        step={goal.info.gpu ? 0.05 : 0.5}
        value={goal.target}
        onchange={(e) => goal.setTarget(e.currentTarget.valueAsNumber)}
      />
      <NativeSelect
        aria-label="How much of the video"
        value={goal.percent}
        onchange={(e) => goal.setPercent(+e.currentTarget.value)}
      >
        <option value={QUICK_SAMPLE}>Quick, {goal.tune.scenes} scenes</option>
        {#each SAMPLE_PERCENTS as v (v)}<option value={v}>{v}%</option>{/each}
      </NativeSelect>
      <Tip text={editable ? 'Search with the job as it is now' : `Not while ${status}`}>
        <Button variant="outline" onclick={run} disabled={!editable || starting || !job.plan}>
          <CrosshairIcon />{r ? 'Search again' : 'Search'}
        </Button>
      </Tip>
    </div>
    {#if goal.minimums.length}
      <div class="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
        {#each goal.minimums as m (m.value)}
          <div class="flex items-center gap-2">
            <label class="flex items-center gap-2">
              <Checkbox checked={m.on} onCheckedChange={(on) => goal.setMinimum(m.value, { on })} />{m.label}
            </label>
            <Input
              class="w-20"
              type="number"
              aria-label={`${m.label}, score`}
              step={m.value === 'ssimulacra2' ? 1 : 0.05}
              disabled={!m.on}
              value={m.min}
              onchange={(e) => goal.setMinimum(m.value, { value: e.currentTarget.valueAsNumber })}
            />
          </div>
        {/each}
      </div>
    {/if}
    <FineTune
      changed={goal.tune.scenes !== TUNE.scenes || goal.tune.verify !== TUNE.verify}
      defaults={{ scenes: TUNE.scenes, verify: TUNE.verify }}
    >
      <div class="flex flex-wrap items-center gap-2">
        <span>Scenes in a Quick sample</span>
        <Input
          class="w-20"
          type="number"
          aria-label="Scenes in a Quick sample"
          min={LIMITS.scenes[0]}
          max={LIMITS.scenes[1]}
          value={goal.tune.scenes}
          onchange={(e) => {
            goal.setNumber('scenes', e.currentTarget.valueAsNumber)
            e.currentTarget.value = String(goal.tune.scenes)
          }}
        />
        <span class="text-xs text-muted-foreground">{LIMITS.scenes.join(' to ')}. Fewer is faster and less sure.</span>
      </div>
      <label class="flex items-center gap-2">
        <Checkbox checked={goal.tune.verify} onCheckedChange={(verify) => goal.setTune({ verify })} />Check the result
        on other scenes
      </label>
      <p class="text-xs text-muted-foreground">The settings optimizer uses these too.</p>
    </FineTune>
    <p class="text-xs text-muted-foreground">
      SSIMULACRA2: 90 visually lossless, 80 very high, 70 high quality. XPSNR: higher is closer to the input.
      {#if goal.gpu}CVVDP (on {goal.gpu}): 10 identical, as seen on a {goal.screen === 'tv' ? '65-inch TV' : 'monitor'} (Settings,
        Test encode). Its targets are starting points: set the one that looks right to you.{/if}
    </p>
  {/if}
  {#if error && !searching}<p class="text-xs text-destructive">The last CRF search failed: {error}</p>{/if}

  {#if r}
    {#if r.done}
      <div class="flex flex-wrap items-center gap-2 text-sm">
        {#if r.crf != null}
          <span>
            <strong class="tabular-nums">CRF {best}</strong> is the highest that reaches {target}{r.exact
              ? ''
              : r.tries.length >= MAX_TRIES
                ? ` (stopped after ${MAX_TRIES} tries, so a CRF between it and the lowest one that failed may also reach it)`
                : " (the encoder's highest CRF)"}.
            {#if r.checked && r.crf === best}
              It does on {r.check_frames?.toLocaleString()} frames of other scenes too.
            {:else if r.checked}
              Other scenes need <strong class="tabular-nums">CRF {r.crf}</strong>.
            {:else if r.checked === false}
              On other scenes not even CRF {r.crf} does, so go lower or search with a larger sample.
            {/if}
          </span>
          {#if job.spec.encoder.crf === r.crf}
            <Badge variant="outline">the job's CRF</Badge>
          {:else}
            <Tip text={editable ? `Set the job's CRF to ${r.crf}` : `Not while ${status}`}>
              <Button size="sm" variant="outline" disabled={!editable} onclick={() => r.crf != null && onapply(r.crf)}>
                <CheckIcon />Use CRF {r.crf}
              </Button>
            </Tip>
          {/if}
        {:else}
          <span>No CRF tried reaches {target}, not even CRF {tries[0]?.crf}.</span>
        {/if}
      </div>
      {#if over}<p class="text-sm text-warning">{over} A lower target makes it smaller.</p>{/if}
    {:else if !searching && !waiting}
      <p class="text-xs text-muted-foreground">Stopped after {r.tries.length} tries, for {target}.</p>
    {/if}
    {#if tries.length}
      <div class="overflow-x-auto">
        <table class="readout w-full text-sm">
          <thead class="text-xs text-muted-foreground">
            <tr class="text-left">
              <th class="py-1 pr-3 font-normal">CRF</th>
              <th class="py-1 pr-3 font-normal">Bitrate</th>
              <th class="py-1 pr-3 font-normal">
                <Tip
                  text="The video stream at the sample's bitrate, without container overhead. A rough guide: a Quick sample's can be 20 to 30% off"
                  >Whole video</Tip
                >
              </th>
              <th class="py-1 pr-3 font-normal">SSIMULACRA2</th>
              <th class="py-1 pr-3 font-normal">worst 5%</th>
              {#if withXpsnr}<th class="py-1 pr-3 font-normal">XPSNR</th>{/if}
              {#if withCvvdp}
                <th class="py-1 pr-3 font-normal">CVVDP</th>
                <th class="py-1 font-normal">worst block</th>
              {/if}
            </tr>
          </thead>
          <tbody>
            {#each [...tries.map( (t) => ({ t, other: false }) ), ...checks.map( (t) => ({ t, other: true }) )] as { t, other } (`${other} ${t.crf}`)}
              <tr class={t.crf === r.crf ? 'font-medium text-primary' : passes(t) ? '' : 'text-muted-foreground'}>
                <td class="py-0.5 pr-3">
                  <Tip text={passes(t) ? `Reaches ${target}` : `Below ${target}`}>
                    {t.crf}{other ? ', other scenes' : ''}{#if passes(t)}<CheckIcon
                        class="ml-1 inline size-3.5 align-[-2px]"
                        role="img"
                        aria-label={`Reaches ${target}`}
                      />{/if}
                  </Tip>
                </td>
                <td class="py-0.5 pr-3">{t.kbps != null ? `${Math.round(t.kbps).toLocaleString()} kb/s` : '—'}</td>
                <td class="py-0.5 pr-3">{size(t.estimate_mb)}</td>
                <td class="py-0.5 pr-3">{score(t.ssimulacra2)}</td>
                <td class="py-0.5 pr-3">{score(t.ssimulacra2_p5)}</td>
                {#if withXpsnr}<td class="py-0.5 pr-3">{score(t.xpsnr, ' dB')}</td>{/if}
                {#if withCvvdp}
                  <td class="py-0.5 pr-3">{score(t.cvvdp, '', 2)}</td>
                  <td class="py-0.5">{score(t.cvvdp_worst, '', 2)}</td>
                {/if}
              </tr>
            {/each}
          </tbody>
        </table>
      </div>
      <p class="readout text-xs text-muted-foreground">
        {r.frames.toLocaleString()} of {r.total_frames.toLocaleString()} frames ({r.percent
          ? `${r.percent}%`
          : 'Quick'}), {r.encoder}, from CRF {r.start}
        · {new Date(r.started).toLocaleString()}
      </p>
    {/if}
  {/if}
</section>
