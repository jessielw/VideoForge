import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readRekt, rektLabel, writeRekt } from '../src/lib/rektLines.ts'

const PRESET =
  'import rekt\n' +
  'clip = rekt.rektlvls(clip, rownum=[0, -1], rowval=[0, 0], colnum=[0, -1], colval=[0, 0])\n' +
  '# rownum: rows from the top (0, 1, ...) or the bottom (-1, -2, ...); colnum: columns from the left or right\n' +
  '# rowval / colval: one per line, -100 (darker) to 100 (brighter); 0 leaves the line alone'

test('the lists read as sides and lines in from the edge', () => {
  assert.deepEqual(readRekt(PRESET), [
    { side: 'top', line: 1, value: 0 },
    { side: 'bottom', line: 1, value: 0 },
    { side: 'left', line: 1, value: 0 },
    { side: 'right', line: 1, value: 0 },
  ])
  const s = 'clip = rekt.rektlvls(clip, rownum=[1, -2], rowval=[8, -4], colnum=[], colval=[])'
  assert.deepEqual(readRekt(s), [
    { side: 'top', line: 2, value: 8 },
    { side: 'bottom', line: 2, value: -4 },
  ])
})

test('a script the boxes cannot stand for reads as null', () => {
  assert.equal(readRekt('clip = core.deblock.Deblock(clip, quant=25)'), null)
  assert.equal(readRekt('clip = rekt.rektlvls(clip, rownum=[0], rowval=[1, 2], colnum=[], colval=[])'), null)
  assert.equal(readRekt('clip = rekt.rektlvls(clip, rownum=0, rowval=[1], colnum=[], colval=[])'), null)
  assert.equal(readRekt('clip = rekt.rektlvls(clip, rownum=[n], rowval=[1], colnum=[], colval=[])'), null)
  assert.equal(readRekt('clip = rekt.rektlvls(clip, rownum=[0], rowval=[1])'), null) // columns missing
  assert.equal(readRekt(PRESET + '\nclip = rekt.rektlvls(clip, rownum=[2], rowval=[3], colnum=[], colval=[])'), null)
})

test('lines are written back, the rest of the script kept', () => {
  const out = writeRekt(PRESET, [
    { side: 'right', line: 1, value: 12 },
    { side: 'top', line: 3, value: -150 },
    { side: 'bottom', line: 0, value: 4.4 },
  ])
  assert.equal(
    out,
    PRESET.replace(
      'rownum=[0, -1], rowval=[0, 0], colnum=[0, -1], colval=[0, 0]',
      'rownum=[2, -1], rowval=[-100, 4], colnum=[-1], colval=[12]',
    ),
  )
  assert.deepEqual(
    writeRekt(PRESET, []).match(/rektlvls\(.*\)/)?.[0],
    'rektlvls(clip, rownum=[], rowval=[], colnum=[], colval=[])',
  )
  const odd = 'clip = rekt.rektlvls(clip, rownum=[n], rowval=[1], colnum=[], colval=[])'
  assert.equal(writeRekt(odd, []), odd)
})

test('the readout names the lines changed', () => {
  assert.equal(rektLabel(readRekt(PRESET)!), 'none')
  assert.equal(
    rektLabel([
      { side: 'top', line: 1, value: 8 },
      { side: 'right', line: 2, value: -4 },
      { side: 'left', line: 1, value: 0 },
    ]),
    'T1+8 R2-4',
  )
})
