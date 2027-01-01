// What the Encoder tab's CRF search and settings optimizer look for: the score, its target, other scores' minimums and
// how much of the video to encode. Typed in the CRF search card, used by both, and kept in the browser.
import { api } from './api'
import { QUICK_SAMPLE, SAMPLE_PERCENTS, type SearchMetric, type SearchTry } from './types'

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
}
const KEY = 'videoforge.crfSearch' // Saved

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

class SearchGoal {
  #saved = $state<Saved>(readSaved())
  gpu = $state('') // what CVVDP runs on; '' without one

  offered = $derived(METRICS.filter((m) => !m.gpu || this.gpu))
  metric = $derived<SearchMetric>(
    this.offered.some((m) => m.value === this.#saved.metric) ? this.#saved.metric : 'ssimulacra2',
  )
  info = $derived(METRICS.find((m) => m.value === this.metric) ?? METRICS[0])
  target = $derived(this.#saved.targets[this.metric] ?? this.info.fallback)
  percent = $derived(this.#saved.percent)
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
      (found) => (this.gpu = found.gpu ?? ''),
      () => {}, // CVVDP isn't offered
    )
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

type Asked = { metric: SearchMetric; target: number; also?: Partial<Record<SearchMetric, number>> }

function minimums(r: Asked): [SearchMetric, number][] {
  return [[r.metric, r.target], ...(Object.entries(r.also ?? {}) as [SearchMetric, number][])]
}

/** "CVVDP 9.6, SSIMULACRA2 70" */
export function goalText(r: Asked): string {
  return minimums(r)
    .map(([metric, value]) => {
      const m = METRICS.find((m) => m.value === metric) ?? METRICS[0]
      return `${m.label} ${value}${m.unit}`
    })
    .join(', ')
}

export function reaches(t: SearchTry, r: Asked): boolean {
  return minimums(r).every(([m, min]) => {
    const v = t[m]
    return v != null && v >= min
  })
}
