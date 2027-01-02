<script lang="ts">
  // The Encoder tab's settings optimizer (core/pipeline/optimize.py; x264 and x265): which settings give the smallest
  // video at the CRF search card's target, one changed at a time on the same sample. It runs in the index lane; each
  // try shows as it ends, and Use puts the settings found and their CRF on the job.
  import { toast } from 'svelte-sonner'
  import { api } from '../lib/api'
  import { app } from '../lib/state.svelte'
  import { saves } from '../lib/saves'
  import { duration } from '../lib/format'
  import { goalText, LIMITS, MODES, searchGoal as goal, SURE, type Mode } from '../lib/searchGoal.svelte'
  import { overSource } from '../lib/optimizerTries'
  import { QUICK_SAMPLE, type JobDetail, type OptimizeResult, type OptimizeVariant } from '../lib/types'
  import CheckIcon from '@lucide/svelte/icons/check'
  import SlidersIcon from '@lucide/svelte/icons/sliders-horizontal'
  import SquareIcon from '@lucide/svelte/icons/square'
  import { Badge } from '$lib/components/ui/badge'
  import { Button } from '$lib/components/ui/button'
  import { Checkbox } from '$lib/components/ui/checkbox'
  import { Input } from '$lib/components/ui/input'
  import { NativeSelect } from '$lib/components/ui/native-select'
  import * as ToggleGroup from '$lib/components/ui/toggle-group'
  import FineTune from './FineTune.svelte'
  import Tip from './Tip.svelte'

  let {
    job,
    editable,
    onapply,
    ontries,
  }: {
    job: JobDetail
    editable: boolean
    onapply: (options: Record<string, string>, crf: number) => void
    ontries: () => void
  } = $props()

  let starting = $state(false)
  const live = $derived(app.jobs.find((j) => j.id === job.id)) // live status and progress
  const status = $derived(live?.status ?? job.status)
  const mine = $derived(!!live?.optimizing) // the lane's test encode for the job is this
  const running = $derived(status === 'sampling' && mine)
  const waiting = $derived(!!live?.sample_waiting && mine)
  const error = $derived(live?.optimize_error ?? job.optimize_error)
  const r = $derived(job.optimized)
  const over = $derived(
    r?.done ? overSource((r.options ? r.winner : r.baseline)?.estimate_mb, job.tracks?.video?.size_bytes) : '',
  )
  const crfMode = $derived(job.spec.encoder.rate_control === 'crf')
  const asked = $derived(goalText({ ...goal.asked, screen: goal.screen }))
  const choices = $derived(goal.settings(job.spec.encoder.encoder))
  const tried = $derived(choices.filter((s) => s.on).map((s) => s.name))
  const tuned = $derived(goal.mode === 'custom' || Object.keys(goal.tune.settings).length > 0)
  const used = $derived(
    !!r?.options &&
      job.spec.encoder.crf === r.crf &&
      JSON.stringify(job.spec.encoder.options) === JSON.stringify(r.options),
  )

  async function run() {
    starting = true
    try {
      await saves.flush()
      const { budget, saving, sure, combos, grain } = goal.tune
      const res = await api.optimize(job.id, goal.asked, {
        grain,
        budget,
        min_saving: saving,
        sure,
        combos,
        settings: tried,
      })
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

  // "at least 2.9%": what the saving is for sure
  function atLeast(v: number | null | undefined): string {
    return v == null ? '' : v > 0 ? `, at least ${percent(v)},` : ', but it could be chance,'
  }

  // Saves enough, but some mixes of the scenes don't
  function chance(v: OptimizeVariant, r: OptimizeResult): boolean {
    return v.gain >= r.gain && v.least != null && v.least <= 0
  }

  function lostGrain(r: OptimizeResult): boolean {
    return !!r.grain_loss && r.grain != null && r.grain < 1 - r.grain_loss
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
    one setting at a time, and keeps a change only when it saves {goal.tune.saving}% or more at that target. The preset
    and the extra arguments stay as they are.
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
      <ToggleGroup.Root
        type="single"
        variant="outline"
        spacing={1}
        aria-label="How far to look"
        aria-describedby="optimize-mode-help"
        value={goal.mode}
        onValueChange={(v) => v && goal.setTune(MODES[v as Mode])}
      >
        {#each [['quick', 'Quick'], ['deep', 'Deep']] as [value, label] (value)}
          <ToggleGroup.Item
            {value}
            class="px-4 data-[state=on]:border-primary data-[state=on]:bg-primary/15 data-[state=on]:text-foreground"
            >{label}</ToggleGroup.Item
          >
        {/each}
      </ToggleGroup.Root>
      {#if goal.mode === 'custom'}<Badge variant="outline">Custom</Badge>{/if}
      <span id="optimize-mode-help" class="text-xs text-muted-foreground"
        >Deep uses more scenes, and tries the settings that keep grain while checking that it stays. It takes about
        three times as long.</span
      >
    </div>
    <div class="flex flex-wrap items-center gap-2">
      <Tip text={editable ? "Starts from the job's settings as they are now" : `Not while ${status}`}>
        <Button variant="outline" onclick={run} disabled={!editable || starting || !job.plan || !tried.length}>
          <SlidersIcon />{r ? 'Optimize again' : 'Optimize'}
        </Button>
      </Tip>
      <span class="text-xs text-muted-foreground"
        >for {asked}, {goal.percent === QUICK_SAMPLE ? 'Quick sample' : `${goal.percent}% sample`}, {goal.tune.budget} encodes
        at most</span
      >
    </div>
    <FineTune changed={tuned} defaults={{ ...MODES[goal.mode === 'deep' ? 'deep' : 'quick'], settings: {} }}>
      <div class="flex flex-wrap items-center gap-2">
        <span>Encodes at most</span>
        <Input
          class="w-20"
          type="number"
          aria-label="Encodes at most"
          min={LIMITS.budget[0]}
          max={LIMITS.budget[1]}
          value={goal.tune.budget}
          onchange={(e) => {
            goal.setNumber('budget', e.currentTarget.valueAsNumber)
            e.currentTarget.value = String(goal.tune.budget)
          }}
        />
        <span class="text-xs text-muted-foreground">{LIMITS.budget.join(' to ')}, the CRF searches' included.</span>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <span>Keep a change that saves</span>
        <Input
          class="w-20"
          type="number"
          aria-label="Percent a change has to save"
          min={LIMITS.saving[0]}
          max={LIMITS.saving[1]}
          step={0.25}
          value={goal.tune.saving}
          onchange={(e) => {
            goal.setNumber('saving', e.currentTarget.valueAsNumber)
            e.currentTarget.value = String(goal.tune.saving)
          }}
        />
        <span>% or more</span>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <label for="optimize-sure">Be sure the result saves</label>
        <NativeSelect
          id="optimize-sure"
          aria-describedby="optimize-sure-help"
          value={goal.tune.sure}
          onchange={(e) => goal.setTune({ sure: +e.currentTarget.value })}
        >
          {#each SURE as v (v)}<option value={v}>{v ? `${v}%` : 'Off'}</option>{/each}
        </NativeSelect>
        <span id="optimize-sure-help" class="text-xs text-muted-foreground"
          >Otherwise keep your settings. It misses some real savings.</span
        >
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <label for="optimize-combos">Combinations to try</label>
        <Input
          id="optimize-combos"
          class="w-20"
          type="number"
          aria-describedby="optimize-combos-help"
          min={LIMITS.combos[0]}
          max={LIMITS.combos[1]}
          value={goal.tune.combos}
          onchange={(e) => {
            goal.setNumber('combos', e.currentTarget.valueAsNumber)
            e.currentTarget.value = String(goal.tune.combos)
          }}
        />
        <span id="optimize-combos-help" class="text-xs text-muted-foreground"
          >{LIMITS.combos.join(' to ')}, of changes that came close.</span
        >
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <label class="flex items-center gap-2">
          <Checkbox
            checked={goal.tune.grain > 0}
            onCheckedChange={(on) => goal.setTune({ grain: on ? MODES.deep.grain : 0 })}
          />Keep grain:
        </label>
        <label for="optimize-grain">lose at most</label>
        <Input
          id="optimize-grain"
          class="w-20"
          type="number"
          aria-describedby="optimize-grain-help"
          disabled={!goal.tune.grain}
          min={LIMITS.grain[0]}
          max={LIMITS.grain[1]}
          value={goal.tune.grain || MODES.deep.grain}
          onchange={(e) => {
            goal.setNumber('grain', e.currentTarget.valueAsNumber)
            e.currentTarget.value = String(goal.tune.grain)
          }}
        />
        <span>%</span>
        <span id="optimize-grain-help" class="text-xs text-muted-foreground"
          >Of what your settings keep, {LIMITS.grain.join(' to ')}. Also tries the settings that keep grain.</span
        >
      </div>
      <fieldset class="space-y-2">
        <legend>Settings to try</legend>
        <div class="flex flex-wrap gap-x-4 gap-y-2">
          {#each choices as s (s.name)}
            <label class="readout flex items-center gap-2">
              <Checkbox
                checked={s.on}
                onCheckedChange={(on) => goal.setTune({ settings: { ...goal.tune.settings, [s.name]: on } })}
              />{s.name}
            </label>
          {/each}
        </div>
      </fieldset>
      {#if !tried.length}<p class="text-xs text-destructive">Tick at least one setting.</p>{/if}
    </FineTune>
    {#if !goal.tune.grain && choices.some((s) => s.psy && s.on)}
      <p class="text-xs text-warning">
        psy-rd{job.spec.encoder.encoder === 'x265' ? ', psy-rdoq' : ''} and deblock keep grain and sharpness. Scores often
        count that as error, so the optimizer tends to turn them down. Compare the picture before you use its settings.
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
            <strong class="tabular-nums">{percent(r.saving)} smaller</strong>{atLeast(r.least)} for {goalText(r)}, {r.unseen
              ? "measured on scenes the tries didn't see"
              : 'measured on the sample only'}: {found(r)}, at CRF {crf}.{r.grain != null
              ? ` It has ${Math.round(100 * r.grain)}% of the grain your settings keep.`
              : ''}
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
              : lostGrain(r)
                ? `has only ${Math.round(100 * (r.grain ?? 0))}% of the grain your settings keep`
                : `is ${percent(r.saving)} ${r.saving >= 0 ? 'smaller' : 'larger'}${r.unseen ? ' on other scenes' : ''}${
                    r.saving >= r.gain && r.least != null && r.least <= 0 ? ', which could be chance' : ''
                  }`}.
          </span>
        {:else}
          <span>Keep your settings: nothing tried saves {+(100 * r.gain).toFixed(2)}% for {goalText(r)}.</span>
        {/if}
      </div>
    {:else if !running && !waiting}
      <p class="text-xs text-muted-foreground">
        Stopped after {r.variants.length} changes, for {goalText(r)}. The next run reuses them.
      </p>
    {/if}
    {#if over}<p class="text-sm text-warning">{over} A lower target makes it smaller.</p>{/if}
    {#if r.grainy === false}
      <p class="text-xs text-muted-foreground">
        Grain can't be measured here: too little of the scenes is flat and still, or has any. So it wasn't checked, and
        the settings that keep it weren't tried.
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
                <td class="py-0.5 pr-3"
                  >{percent(v.gain)}
                  {v.gain >= 0 ? 'smaller' : 'larger'}{v.grainless
                    ? `, but ${Math.round(100 * (v.grain ?? 0))}% of the grain`
                    : chance(v, r)
                      ? ', could be chance'
                      : ''}</td
                >
                <td class="py-0.5 pr-3">{Math.round(v.result.kbps ?? 0).toLocaleString()} kb/s</td>
                <td class="py-0.5">{duration(v.result.seconds)}</td>
              </tr>
            {/each}
          </tbody>
        </table>
      </div>
      {#if r.measurements?.length}
        <Button variant="outline" size="sm" onclick={ontries}>Show every try ({r.measurements.length})</Button>
      {/if}
      <p class="readout text-xs text-muted-foreground">
        {r.frames.toLocaleString()} of {r.total_frames.toLocaleString()} frames ({r.percent
          ? `${r.percent}%`
          : 'Quick'}), {r.encoder}
        · {new Date(r.started).toLocaleString()}
      </p>
    {/if}
  {/if}
</section>
