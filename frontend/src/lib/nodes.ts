// The machines jobs run on (Settings › Nodes): this one, and the nodes that connect to it.
import { ENCODERS } from './types.ts'
import type { JobSummary, Machine, Takes } from './types.ts'

/** What a machine can be limited to (server/takes.py): the encoders, and jobs that encode no video. */
export const TAKES_KINDS: [string, string][] = [...ENCODERS, ['remux', 'Remux / reuse']]
export const RESOLUTIONS = ['480p', '576p', '720p', '1080p', '1440p', '2160p']

/** A machine's limits for its row; "" when it takes any job. */
export function takesText({ encoders, min_resolution: low, max_resolution: high }: Takes): string {
  const names = encoders && TAKES_KINDS.filter(([kind]) => encoders.includes(kind)).map(([, label]) => label)
  const sizes =
    low && high ? (low === high ? low : `${low} to ${high}`) : low ? `${low} and up` : high && `up to ${high}`
  const limits = [names?.join(', '), sizes].filter(Boolean).join(', ')
  return limits && `Only takes ${limits}`
}

/** Run on choices: any machine, then each one, with why it takes no job now. */
export function runOnChoices(nodes: Machine[]): { value: string; label: string }[] {
  return [
    { value: '', label: 'Any machine' },
    ...nodes.map((n) => ({ value: n.id, label: n.name + (n.enabled ? (n.online ? '' : ' (offline)') : ' (off)') })),
  ]
}

export function machineName(nodes: Machine[], id: string | null | undefined): string {
  return nodes.find((n) => n.id === id)?.name ?? 'another machine'
}

/** A job's machine for its queue row: where it runs, ran, or is set to run. "" with only this machine set up. */
export function whereText(job: JobSummary, nodes: Machine[]): string {
  if (nodes.length < 2) return ''
  if (job.status === 'running') return `On ${job.on_node ? machineName(nodes, job.on_node) : 'this machine'}`
  if (['done', 'failed', 'invalid', 'cancelled', 'paused'].includes(job.status) && job.ran_on)
    return `Ran on ${job.ran_on}`
  return job.node ? `Runs on ${job.node === 'local' ? 'this machine' : machineName(nodes, job.node)}` : ''
}

export function nodeStatus(n: Machine): { text: string; tone: string } {
  if (!n.enabled) return { text: 'Off', tone: 'text-muted-foreground' }
  if (n.online) return { text: 'Online', tone: 'text-success' }
  if (n.problem) return { text: n.problem, tone: 'text-destructive' }
  return { text: n.seen ? 'Offline' : 'Not connected yet', tone: 'text-warning' }
}

// Quoted for cmd, PowerShell and POSIX shells alike: a name keeps only what's safe inside double quotes in all three.
export function nodeCommand(hub: string, key: string, name: string): string {
  return `videoforge node --hub ${hub} --key ${key} --name "${name.replace(/["$`\\%!]/g, '')}"`
}

/** An address only this computer can open. */
export function onlyLocal(hub: string): boolean {
  return ['localhost', '127.0.0.1', '[::1]'].includes(new URL(hub).hostname)
}

export function moved(ids: string[], id: string, by: -1 | 1): string[] {
  const at = ids.indexOf(id)
  const to = at + by
  if (at < 0 || to < 0 || to >= ids.length) return ids
  const next = [...ids]
  ;[next[at], next[to]] = [next[to], next[at]]
  return next
}
