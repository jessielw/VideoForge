import assert from 'node:assert/strict'
import { test } from 'node:test'
import { moved, nodeCommand, nodeStatus, onlyLocal, runOnChoices, takesText, whereText } from '../src/lib/nodes.ts'
import type { JobSummary, Machine } from '../src/lib/types.ts'

const machine = (id: string, extra: Partial<Machine> = {}): Machine => ({
  id,
  name: id,
  local: id === 'local',
  enabled: true,
  takes: { encoders: null, min_resolution: '', max_resolution: '' },
  online: true,
  problem: '',
  seen: null,
  tag: id,
  access: 'same',
  rules: [],
  concurrency: null,
  cache_gb: 200,
  version: '1',
  windows: true,
  work_root: null,
  rule_sets: [],
  tools: {},
  ...extra,
})
const local = machine('local', { name: 'This machine' })
const job = (extra: Partial<JobSummary>) =>
  ({ status: 'ready', node: '', on_node: null, ran_on: '', ...extra }) as JobSummary

test('a job says where it runs, ran or will run, once there is a node', () => {
  const nodes = [local, machine('a')]
  assert.equal(whereText(job({ status: 'running' }), [local]), '')
  assert.equal(whereText(job({ status: 'running' }), nodes), 'On this machine')
  assert.equal(whereText(job({ status: 'running', on_node: 'a' }), nodes), 'On a')
  assert.equal(whereText(job({ status: 'done', ran_on: 'gone' }), nodes), 'Ran on gone')
  assert.equal(whereText(job({ node: 'a' }), nodes), 'Runs on a')
  assert.equal(whereText(job({ node: 'local' }), nodes), 'Runs on this machine')
  assert.equal(whereText(job({}), nodes), '')
})

test('a machine says which jobs it is limited to', () => {
  const text = (encoders: string[] | null, min_resolution = '', max_resolution = '') =>
    takesText({ encoders, min_resolution, max_resolution })
  assert.equal(text(null), '')
  assert.equal(text(['remux', 'svtav1']), 'Only takes SVT-AV1, Remux / reuse')
  assert.equal(text(['x265'], '2160p', '2160p'), 'Only takes x265, 2160p')
  assert.equal(text(null, '720p', '1080p'), 'Only takes 720p to 1080p')
  assert.equal(text(null, '1080p'), 'Only takes 1080p and up')
  assert.equal(text(null, '', '1080p'), 'Only takes up to 1080p')
})

test('the choices and the status say why a machine takes no job', () => {
  const nodes = [local, machine('a', { online: false }), machine('b', { enabled: false })]
  assert.deepEqual(
    runOnChoices(nodes).map((c) => c.label),
    ['Any machine', 'This machine', 'a (offline)', 'b (off)'],
  )
  assert.equal(nodeStatus(machine('a', { online: false })).text, 'Not connected yet')
  assert.equal(nodeStatus(machine('a', { online: false, seen: 1 })).text, 'Offline')
  assert.equal(nodeStatus(machine('a', { online: false, problem: 'Another version' })).text, 'Another version')
})

test('the command quotes the name so no shell runs a part of it', () => {
  assert.equal(
    nodeCommand('http://hub:8765', 'k', 'a "b" $(x) `y` %Z%!'),
    'videoforge node --hub http://hub:8765 --key k --name "a b (x) y Z"',
  )
  assert.ok(onlyLocal('http://localhost:8765') && onlyLocal('http://[::1]:1') && !onlyLocal('http://192.168.1.2:1'))
})

test('moving stops at the ends', () => {
  assert.deepEqual(moved(['a', 'b', 'c'], 'c', -1), ['a', 'c', 'b'])
  assert.deepEqual(moved(['a', 'b'], 'a', -1), ['a', 'b'])
})
