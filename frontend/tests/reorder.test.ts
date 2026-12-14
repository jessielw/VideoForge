import assert from 'node:assert/strict'
import { test } from 'node:test'
import { follow, landing, moveTo } from '../src/lib/reorder.ts'

const L = ['a', 'b', 'c', 'd']

test('an item moves to the gap it is dropped in', () => {
  assert.deepEqual(moveTo(L, 0, 4), ['b', 'c', 'd', 'a']) // to the bottom
  assert.deepEqual(moveTo(L, 3, 0), ['d', 'a', 'b', 'c']) // to the top
  assert.deepEqual(moveTo(L, 1, 3), ['a', 'c', 'b', 'd']) // down one
  assert.deepEqual(moveTo(L, 2, 1), ['a', 'c', 'b', 'd']) // up one
})

test('a drop in the gaps either side of the item leaves the list as it was', () => {
  assert.deepEqual(moveTo(L, 1, 1), L)
  assert.deepEqual(moveTo(L, 1, 2), L)
  assert.equal(landing(1, 1), 1)
  assert.equal(landing(1, 2), 1)
})

test('another index follows the move', () => {
  // b (1) to the bottom: c and d go up one, a stays.
  const to = landing(1, 4)
  assert.deepEqual(
    [0, 1, 2, 3].map((i) => follow(i, 1, to)),
    [0, 3, 1, 2],
  )
  // d (3) to the top: the rest go down one.
  assert.deepEqual(
    [0, 1, 2, 3].map((i) => follow(i, 3, 0)),
    [1, 2, 3, 0],
  )
})
