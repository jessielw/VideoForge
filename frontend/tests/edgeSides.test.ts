import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readSides, sidesLabel, writeSide } from '../src/lib/edgeSides.ts'

const FB = "clip = core.fb.FillBorders(clip, left=2, top=0, right=2, bottom=0, mode='fillmargins')  # or fixborders"
const REF =
  'clip = core.edgefixer.Reference(clip, core.std.BoxBlur(clip, hradius=1, vpasses=0), left=1, right=1, radius=0)\n' +
  'clip = core.edgefixer.Reference(clip, core.std.BoxBlur(clip, vradius=1, hpasses=0), top=0, bottom=3, radius=0)'

test('the four sides are read, across lines too', () => {
  assert.deepEqual(readSides(FB), { left: 2, top: 0, right: 2, bottom: 0 })
  assert.deepEqual(readSides(REF), { left: 1, top: 0, right: 1, bottom: 3 })
})

test('a script the boxes cannot stand for reads as null', () => {
  assert.equal(readSides('clip = core.deblock.Deblock(clip, quant=25)'), null)
  assert.equal(readSides('clip = f(clip, left=2, top=0, right=2)'), null) // a side missing
  assert.equal(readSides(FB + '\nclip = g(clip, left=4)'), null) // a side twice
  assert.equal(readSides('clip = f(clip, left=w, top=0, right=2, bottom=0)'), null) // not a number
  assert.equal(readSides(''), null)
})

test('one side is written, the rest of the lines kept', () => {
  assert.equal(writeSide(FB, 'top', 3), FB.replace('top=0', 'top=3'))
  assert.equal(writeSide(REF, 'bottom', 0), REF.replace('bottom=3', 'bottom=0'))
  assert.equal(writeSide(FB, 'left', -1), FB.replace('left=2', 'left=0'))
  assert.equal(writeSide(FB, 'left', NaN), FB.replace('left=2', 'left=0'))
  const odd = 'clip = f(clip, left=w)'
  assert.equal(writeSide(odd, 'left', 3), odd)
})

test('the readout names the sides set', () => {
  assert.equal(sidesLabel({ left: 2, top: 0, right: 2, bottom: 0 }), 'L2 R2')
  assert.equal(sidesLabel({ left: 0, top: 0, right: 0, bottom: 0 }), 'none')
})
