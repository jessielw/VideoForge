import assert from 'node:assert/strict'
import { test } from 'node:test'
import { overSource, tryName, tryReason, tryRows } from '../src/lib/optimizerTries.ts'
import type { OptimizeMeasurement, OptimizeResult } from '../src/lib/types.ts'

const tried = (
  phase: OptimizeMeasurement['phase'],
  crf: number,
  kbps: number,
  more: Partial<OptimizeMeasurement> = {},
) =>
  ({
    phase,
    label: phase === 'variant' ? 'aq-mode 3' : '',
    options: phase === 'baseline' ? {} : { 'aq-mode': '3' },
    result: { crf, kbps },
    passed: true,
    check: false,
    decision: '',
    ...more,
  }) as OptimizeMeasurement

const run = {
  gain: 0.01,
  measurements: [
    tried('baseline', 18, 9000, { passed: false }),
    tried('baseline', 14, 20000),
    tried('baseline', 14, 21000, { check: true }),
    tried('variant', 14, 19000, { decision: 'kept', gain: 0.053 }),
    tried('finalist', 14.5, 18000),
    tried('finalist', 14.5, 18500, { check: true, passed: false }),
  ],
} as OptimizeResult

test('the smallest encode that reaches the target comes first, and each knows how it did on other scenes', () => {
  assert.deepEqual(
    tryRows(run, 'tried').map((m) => [m.number, m.unseen]),
    [
      [1, null],
      [2, true],
      [3, true],
      [4, null],
      [5, false],
      [6, false],
    ],
  )
  assert.deepEqual(
    tryRows(run, 'size').map((m) => m.number),
    [5, 4, 2, 1, 3, 6],
  )
  assert.deepEqual(tryRows({ ...run, measurements: undefined }, 'size'), []) // a run from an older version
  assert.deepEqual(run.measurements?.slice(2, 5).map(tryName), ['Your settings', 'aq-mode 3', 'The result'])
})

test('a change says why it was kept or not', () => {
  const why = (more: Partial<OptimizeMeasurement>) => tryReason(tried('variant', 18, 1, more), run)
  assert.equal(why({ decision: 'kept', gain: 0.053 }), 'Kept: 5.3% smaller')
  assert.equal(why({ decision: 'not-kept', gain: -0.012 }), 'Not kept: 1.2% larger')
  assert.equal(why({ decision: 'not-kept', gain: 0.004 }), 'Not kept: only 0.4% smaller, and 1% is needed')
  assert.equal(why({ decision: 'grain-loss', gain: 0.04, grain: 0.9 }), 'Not kept: 4.0% smaller, but 90% of the grain')
  assert.equal(why({ decision: 'retune' }), 'Tried again at another CRF')
  assert.equal(why({}), '')
})

test('only a result larger than a source of known size is called larger', () => {
  assert.match(overSource(20_000, 13_700_000_000), /about 20\.0 GB .* larger than the source's 13\.7 GB/)
  assert.equal(overSource(10_000, 13_700_000_000), '')
  assert.equal(overSource(20_000, null), '')
  assert.equal(overSource(null, 13_700_000_000), '')
})
