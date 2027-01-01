<script lang="ts">
  // The Encoder tab's CRF search (core/pipeline/crfsearch.py): the test encode (SampleCard) at several CRFs, each
  // scored against the encoder's input, for the highest CRF whose score still reaches a target. It runs in the
  // index lane like the test encode; each try shows as it ends, and Use puts the CRF found on the job. The metric,
  // its targets and the percent are kept in the browser.
  import { toast } from 'svelte-sonner'
  import { api } from '../lib/api'
  import { app } from '../lib/state.svelte'
  import { saves } from '../lib/saves'
  import { duration } from '../lib/format'
  import { QUICK_SAMPLE, SAMPLE_PERCENTS, type JobDetail, type SearchMetric, type SearchTry } from '../lib/types'
  import CheckIcon from '@lucide/svelte/icons/check'
  import CrosshairIcon from '@lucide/svelte/icons/crosshair'
  import SquareIcon from '@lucide/svelte/icons/square'
  import { Badge } from '$lib/components/ui/badge'
  import { Button } from '$lib/components/ui/button'
  import { Checkbox } from '$lib/components/ui/checkbox'
  import { Input } from '$lib/components/ui/input'
  import { NativeSelect } from '$lib/components/ui/native-select'
  import Tip from './Tip.svelte'

  let { job, editable, onapply }: { job: JobDetail; editable: boolean; onapply: (crf: number) => void } = $props()

  // fallback: the target until one is typed; gpu: offered with a GPU for it
  const METRICS: { value: SearchMetric; label: string; unit: string; fallback: number; gpu?: boolean }[] = [
    { value: 'ssimulacra2', label: 'SSIMULACRA2', unit: '', fallback: 80 },
    { value: 'ssimulacra2_p5', label: 'SSIMULACRA2, worst 5%', unit: '', fallback: 70 },
    { value: 'xpsnr', label: 'XPSNR', unit: ' dB', fallback: 42 },
    { value: 'cvvdp', label: 'CVVDP', unit: '', fallback: 9.6, gpu: true },
    { value: 'cvvdp_worst', label: 'CVVDP, worst block', unit: '', fallback: 9.55, gpu: true },
  ]
  // Other scores' minimums, offered next to some targets
  const MINIMUMS: { value: SearchMetric; label: string; next: SearchMetric[]; on: boolean }[] = [
    { value: 'ssimulacra2', label: 'SSIMULACRA2 at least', next: ['cvvdp', 'cvvdp_worst'], on: true },
    { value: 'cvvdp_worst', label: 'worst block at least', next: ['cvvdp'], on: false },
  ]
  type Minimum = { on?: boolean; value?: number }
  // { metric, percent, targets: { [metric]: number }, also: { [metric]: Minimum } }
  const KEY = 'videoforge.crfSearch'
  const MAX_TRIES = 8 // crfsearch.MAX_TRIES

  type Saved = {
    metric: SearchMetric
    percent: number
    targets: Partial<Record<SearchMetric, number>>
    also: Partial<Record<SearchMetric, Minimum>>
  }
  const saved = readSaved()
  let wanted = $state<SearchMetric>(saved.metric)
  let percent = $state(saved.percent)
  let targets = $state(saved.targets)
  let also = $state(saved.also)
  let starting = $state(false)

  let gpu = $state('') // what CVVDP runs on; '' without one
  $effect(() => {
    api.cvvdp().then(
      (found) => (gpu = found.gpu ?? ''),
      () => {}, // CVVDP isn't offered
    )
  })
  const offered = $derived(METRICS.filter((m) => !m.gpu || gpu))
  const metric = $derived<SearchMetric>(offered.some((m) => m.value === wanted) ? wanted : 'ssimulacra2')
  const info = $derived(METRICS.find((m) => m.value === metric) ?? METRICS[0])
  const target = $derived(targets[metric] ?? info.fallback)
  const minimums = $derived(
    MINIMUMS.filter((m) => m.next.includes(metric)).map((m) => ({
      ...m,
      on: also[m.value]?.on ?? m.on,
      // the worst block's follows the target until one is typed
      min: also[m.value]?.value ?? (m.value === 'cvvdp_worst' ? Math.round((target - 0.05) * 100) / 100 : 70),
    })),
  )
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
  const goal = $derived(
    r ? [[r.metric, r.target] as const, ...Object.entries(r.also ?? {})].map(([m, v]) => named(m, v)).join(', ') : '',
  )

  function named(metric: string, value: number): string {
    const m = METRICS.find((m) => m.value === metric) ?? METRICS[0]
    return `${m.label} ${value}${m.unit}`
  }

  function readSaved(): Saved {
    const fallback: Saved = { metric: 'ssimulacra2', percent: QUICK_SAMPLE, targets: {}, also: {} }
    try {
      const v = JSON.parse(localStorage.getItem(KEY) ?? 'null')
      if (!v || typeof v !== 'object') return fallback
      return {
        metric: METRICS.some((m) => m.value === v.metric) ? v.metric : fallback.metric,
        percent: [QUICK_SAMPLE, ...SAMPLE_PERCENTS].includes(v.percent) ? v.percent : fallback.percent,
        targets: v.targets && typeof v.targets === 'object' ? v.targets : {},
        also: v.also && typeof v.also === 'object' ? v.also : {},
      }
    } catch {
      return fallback // storage blocked, or not ours
    }
  }

  function keep() {
    try {
      localStorage.setItem(KEY, JSON.stringify({ metric: wanted, percent, targets, also }))
    } catch {
      /* storage blocked */
    }
  }

  function setTarget(v: number) {
    if (!Number.isFinite(v)) return
    wanted = metric
    targets = { ...targets, [metric]: v }
    keep()
  }

  function setMinimum(m: SearchMetric, change: Minimum) {
    if (change.value !== undefined && !Number.isFinite(change.value)) return
    also = { ...also, [m]: { ...also[m], ...change } }
    keep()
  }

  async function run() {
    starting = true
    try {
      await saves.flush()
      const res = await api.search(
        job.id,
        percent,
        metric,
        target,
        Object.fromEntries(minimums.filter((m) => m.on).map((m) => [m.value, m.min])),
      )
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
    if (!r) return false
    return [[r.metric, r.target] as const, ...Object.entries(r.also ?? {})].every(([m, min]) => {
      const v = t[m as SearchMetric]
      return v != null && v >= min
    })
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
    starting at the job's CRF, and scores each against the encoder's input, for up to {MAX_TRIES} tries. Then it checks the
    CRF found on other scenes, and goes lower if they need it. CRFs already encoded are reused.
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
        value={metric}
        onchange={(e) => {
          wanted = e.currentTarget.value as SearchMetric
          keep()
        }}
      >
        {#each offered as m (m.value)}<option value={m.value}>{m.label}</option>{/each}
      </NativeSelect>
      <span class="text-sm text-muted-foreground">≥</span>
      <Input
        class="w-20"
        type="number"
        aria-label="Target score"
        step={info.gpu ? 0.05 : 0.5}
        value={target}
        onchange={(e) => setTarget(e.currentTarget.valueAsNumber)}
      />
      <NativeSelect
        aria-label="How much of the video"
        value={percent}
        onchange={(e) => {
          percent = +e.currentTarget.value
          keep()
        }}
      >
        <option value={QUICK_SAMPLE}>Quick, 18 scenes</option>
        {#each SAMPLE_PERCENTS as v (v)}<option value={v}>{v}%</option>{/each}
      </NativeSelect>
      <Tip text={editable ? 'Search with the job as it is now' : `Not while ${status}`}>
        <Button variant="outline" onclick={run} disabled={!editable || starting || !job.plan}>
          <CrosshairIcon />{r ? 'Search again' : 'Search'}
        </Button>
      </Tip>
    </div>
    {#if minimums.length}
      <div class="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
        {#each minimums as m (m.value)}
          <div class="flex items-center gap-2">
            <label class="flex items-center gap-2">
              <Checkbox checked={m.on} onCheckedChange={(on) => setMinimum(m.value, { on })} />{m.label}
            </label>
            <Input
              class="w-20"
              type="number"
              aria-label={`${m.label}, score`}
              step={m.value === 'ssimulacra2' ? 1 : 0.05}
              disabled={!m.on}
              value={m.min}
              onchange={(e) => setMinimum(m.value, { value: e.currentTarget.valueAsNumber })}
            />
          </div>
        {/each}
      </div>
    {/if}
    <p class="text-xs text-muted-foreground">
      SSIMULACRA2: 90 visually lossless, 80 very high, 70 high quality. XPSNR: higher is closer to the input.
      {#if gpu}CVVDP (on {gpu}): 10 identical. Its targets are starting points: set the one that looks right to you.{/if}
    </p>
  {/if}
  {#if error && !searching}<p class="text-xs text-destructive">The last CRF search failed: {error}</p>{/if}

  {#if r}
    {#if r.done}
      <div class="flex flex-wrap items-center gap-2 text-sm">
        {#if r.crf != null}
          <span>
            <strong class="tabular-nums">CRF {best}</strong> is the highest that reaches {goal}{r.exact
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
          <span>No CRF tried reaches {goal}, not even CRF {tries[0]?.crf}.</span>
        {/if}
      </div>
    {:else if !searching && !waiting}
      <p class="text-xs text-muted-foreground">Stopped after {r.tries.length} tries, for {goal}.</p>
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
                  <Tip text={passes(t) ? `Reaches ${goal}` : `Below ${goal}`}>
                    {t.crf}{other ? ', other scenes' : ''}{#if passes(t)}<CheckIcon
                        class="ml-1 inline size-3.5 align-[-2px]"
                        role="img"
                        aria-label={`Reaches ${goal}`}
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
