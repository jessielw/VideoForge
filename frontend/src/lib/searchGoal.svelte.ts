// What the Encoder tab's CRF search and settings optimizer look for: the score, its target, other scores' minimums and
// how much of the video to encode. Typed in the CRF search card, used by both, and kept in the browser.
import { api } from './api'
import { QUICK_SAMPLE, SAMPLE_PERCENTS, type CvvdpScreen, type SearchMetric, type SearchTry } from './types'

// fallback: the target until one is typed; gpu: offered with a GPU for it
export const METRICS: { value: SearchMetric; label: string; unit: string; fallback: number; gpu?: boolean }[] = [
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
type Saved = {
  metric: SearchMetric
  percent: number
  targets: Partial<Record<SearchMetric, number>>
  also: Partial<Record<SearchMetric, Minimum>>
  tune: Tune
}
const KEY = 'videoforge.crfSearch' // Saved

// The Fine-tune values of both cards. The server checks the same limits (sample.py, optimize.py).
export type Tune = {
  scenes: number // a Quick sample's
  verify: boolean // check on scenes the tries didn't see
  budget: number // the optimizer's encodes
  saving: number // percent a change has to save to be kept
  sure: number // percent: how sure the result has to be to save anything; 0: don't ask
  combos: number // tries at settings that nearly saved enough, together or again
  grain: number // percent of the grain that may be lost; 0: don't look
  settings: Record<string, boolean> // the optimizer's ticks changed from OPTIMIZER_SETTINGS' on
}
export const LIMITS = {
  scenes: [6, 60],
  budget: [8, 120],
  saving: [0.25, 10],
  combos: [0, 20],
  grain: [2, 20],
} as const
export const SURE = [0, 80, 90, 95]
export const TUNE: Tune = {
  scenes: 18,
  verify: true,
  budget: 24,
  saving: 1,
  sure: 0,
  combos: 0,
  grain: 0,
  settings: {},
}
// The optimizer's two ways to run: what each sets. Other values are "custom".
export const MODES = {
  quick: { scenes: 18, budget: 24, saving: 1, sure: 0, combos: 0, grain: 0 },
  deep: { scenes: 30, budget: 48, saving: 1, sure: 0, combos: 0, grain: 5 },
} as const
export type Mode = keyof typeof MODES

/** What the optimizer can try, in its order (optimize.names); psy: off until ticked, or while grain is kept. */
export const OPTIMIZER_SETTINGS: Record<string, { name: string; psy?: boolean }[]> = {
  x264: [
    ...['bframes', 'aq-mode', 'aq-strength', 'qcomp', 'mbtree', 'rc-lookahead'].map((name) => ({ name })),
    ...['psy-rd', 'deblock'].map((name) => ({ name, psy: true })),
  ],
  x265: [
    ...['bframes', 'aq-mode', 'aq-strength', 'qcomp', 'cutree', 'rc-lookahead'].map((name) => ({ name })),
    ...['psy-rd', 'psy-rdoq', 'deblock'].map((name) => ({ name, psy: true })),
  ],
}

function readTune(v: unknown): Tune {
  const t = (v && typeof v === 'object' ? v : {}) as Partial<Tune>
  const within = (key: keyof typeof LIMITS) => {
    const n = t[key]
    return typeof n === 'number' && n >= LIMITS[key][0] && n <= LIMITS[key][1] ? n : TUNE[key]
  }
  return {
    scenes: within('scenes'),
    verify: typeof t.verify === 'boolean' ? t.verify : TUNE.verify,
    budget: within('budget'),
    saving: within('saving'),
    sure: typeof t.sure === 'number' && SURE.includes(t.sure) ? t.sure : TUNE.sure,
    combos: within('combos'),
    grain: within('grain'),
    settings: t.settings && typeof t.settings === 'object' ? t.settings : {},
  }
}

function readSaved(): Saved {
  const fallback: Saved = { metric: 'ssimulacra2', percent: QUICK_SAMPLE, targets: {}, also: {}, tune: TUNE }
  try {
    const v = JSON.parse(localStorage.getItem(KEY) ?? 'null')
    if (!v || typeof v !== 'object') return fallback
    return {
      metric: METRICS.some((m) => m.value === v.metric) ? v.metric : fallback.metric,
      percent: [QUICK_SAMPLE, ...SAMPLE_PERCENTS].includes(v.percent) ? v.percent : fallback.percent,
      targets: v.targets && typeof v.targets === 'object' ? v.targets : {},
      also: v.also && typeof v.also === 'object' ? v.also : {},
      tune: readTune(v.tune),
    }
  } catch {
    return fallback // storage blocked, or not ours
  }
}

class SearchGoal {
  #saved = $state<Saved>(readSaved())
  gpu = $state('') // what CVVDP runs on; '' without one
  screen = $state<CvvdpScreen>('monitor') // what it looks at the picture on (Settings)

  offered = $derived(METRICS.filter((m) => !m.gpu || this.gpu))
  metric = $derived<SearchMetric>(
    this.offered.some((m) => m.value === this.#saved.metric) ? this.#saved.metric : 'ssimulacra2',
  )
  info = $derived(METRICS.find((m) => m.value === this.metric) ?? METRICS[0])
  target = $derived(this.#saved.targets[this.metric] ?? this.info.fallback)
  percent = $derived(this.#saved.percent)
  tune = $derived(this.#saved.tune)
  mode = $derived<Mode | 'custom'>(
    (Object.keys(MODES) as Mode[]).find((m) =>
      (Object.entries(MODES[m]) as [keyof (typeof MODES)[Mode], number][]).every(([k, v]) => this.tune[k] === v),
    ) ?? 'custom',
  )
  minimums = $derived(
    MINIMUMS.filter((m) => m.next.includes(this.metric)).map((m) => ({
      ...m,
      on: this.#saved.also[m.value]?.on ?? m.on,
      // the worst block's follows the target until one is typed
      min:
        this.#saved.also[m.value]?.value ??
        (m.value === 'cvvdp_worst' ? Math.round((this.target - 0.05) * 100) / 100 : 70),
    })),
  )
  also = $derived(Object.fromEntries(this.minimums.filter((m) => m.on).map((m) => [m.value, m.min])))

  findGpu(): void {
    api.cvvdp().then(
      (found) => {
        this.gpu = found.gpu ?? ''
        this.screen = found.screen ?? 'monitor'
      },
      () => {}, // CVVDP isn't offered
    )
  }

  /** What both runs are asked for (POST /api/queue/search). */
  asked = $derived({
    percent: this.percent,
    metric: this.metric,
    target: this.target,
    also: this.also,
    scenes: this.tune.scenes,
    verify: this.tune.verify,
  })

  settings(encoder: string): { name: string; psy: boolean; on: boolean }[] {
    return (OPTIMIZER_SETTINGS[encoder] ?? []).map(({ name, psy = false }) => ({
      name,
      psy,
      on: this.tune.settings[name] ?? (!psy || this.tune.grain > 0),
    }))
  }

  setTune(change: Partial<Tune>): void {
    this.#keep({ tune: { ...this.tune, ...change } })
  }

  /** A number typed: whole but for the saving, and within its limits. */
  setNumber(key: keyof typeof LIMITS, v: number): void {
    if (!Number.isFinite(v)) return
    const [least, most] = LIMITS[key]
    this.setTune({ [key]: Math.min(most, Math.max(least, key === 'saving' ? v : Math.round(v))) })
  }

  setMetric(metric: SearchMetric): void {
    this.#keep({ metric })
  }

  setPercent(percent: number): void {
    this.#keep({ percent })
  }

  setTarget(v: number): void {
    if (Number.isFinite(v)) this.#keep({ metric: this.metric, targets: { ...this.#saved.targets, [this.metric]: v } })
  }

  setMinimum(m: SearchMetric, change: Minimum): void {
    if (change.value !== undefined && !Number.isFinite(change.value)) return
    this.#keep({ also: { ...this.#saved.also, [m]: { ...this.#saved.also[m], ...change } } })
  }

  #keep(change: Partial<Saved>): void {
    this.#saved = { ...this.#saved, ...change }
    try {
      localStorage.setItem(KEY, JSON.stringify(this.#saved))
    } catch {
      /* storage blocked */
    }
  }
}

export const searchGoal = new SearchGoal()

type Asked = {
  metric: SearchMetric
  target: number
  also?: Partial<Record<SearchMetric, number>>
  screen?: CvvdpScreen
}

function minimums(r: Asked): [SearchMetric, number][] {
  return [[r.metric, r.target], ...(Object.entries(r.also ?? {}) as [SearchMetric, number][])]
}

/** "CVVDP 9.6, SSIMULACRA2 70", and " (on a TV)" when CVVDP looked at one */
export function goalText(r: Asked): string {
  const tv = r.screen === 'tv' && minimums(r).some(([metric]) => metric.startsWith('cvvdp'))
  const said = minimums(r)
    .map(([metric, value]) => {
      const m = METRICS.find((m) => m.value === metric) ?? METRICS[0]
      return `${m.label} ${value}${m.unit}`
    })
    .join(', ')
  return tv ? `${said} (on a TV)` : said
}

export function reaches(t: SearchTry, r: Asked): boolean {
  return minimums(r).every(([m, min]) => {
    const v = t[m]
    return v != null && v >= min
  })
}
