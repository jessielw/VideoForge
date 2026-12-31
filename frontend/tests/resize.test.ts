import assert from 'node:assert/strict'
import test from 'node:test'
import { fitted, outputShape, resizeArgs, sampled } from '../src/lib/resize.ts'

const uhd = { width: 3840, height: 1608, sarNum: 1, sarDen: 1 }
const base = { width: 1920, height: 804, kernel: 'Spline36', keep_ar: false, mod: 2 }

test('reads resize arguments and refuses what the server refuses', () => {
  assert.deepEqual(resizeArgs(" src_top=1,src_height = 1606, dither_type='a, b', ").args, {
    src_top: '1',
    src_height: '1606',
    dither_type: "'a, b'",
  })
  assert.equal(resizeArgs('').error, '')
  assert.equal(resizeArgs(undefined).error, '')
  for (const bad of [
    'src_top',
    '1',
    'src_top=1 src_left=2',
    'src_top=1,,src_left=2',
    'src_top=01',
    'src_top=vs.RGB24',
    'src_top=1)',
    "dither_type='a\\'",
    'width=1280',
    'src_top=1, src_top=2',
    "src_top='1'",
    'src_height=0',
    'src_width=-2',
  ])
    assert.notEqual(resizeArgs(bad).error, '', bad)
})

test('the aspect ratio follows the part the resize reads', () => {
  assert.equal(sampled({ ...base, args: 'src_top=1, src_height=1606' }, uhd).height, 1606)
  assert.equal(fitted({ ...base, keep_ar: true, args: 'src_height=1500.5' }, uhd).height, 750)
  assert.equal(outputShape({ ...base, args: 'src_width=1920' }, uhd), 0.5)
  assert.equal(outputShape(base, uhd), 1)
})
