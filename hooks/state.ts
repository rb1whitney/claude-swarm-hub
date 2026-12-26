// The plugin's values. They survive a reload of the module; changing a shape tag drops what an older version stored.
import { atom, read, update } from 'claude-code'
import type { EngineInterface } from 'claude-code'

import type { Action, Run, View, Worker } from '../types'

type $ = EngineInterface

const view = atom({ plugin: 'swarm-bridge', key: 'view' } as const, { isActive: false, pendingDiscard: '', folder: '', from: '', held: '' } as View, { shape: 'view-3' })
const runs = atom({ plugin: 'swarm-bridge', key: 'runs' } as const, [] as Run[], { shape: 'runs-1' })
const start = atom({ plugin: 'swarm-bridge', key: 'start' } as const, [] as Action[], { shape: 'start-1' })
const workers = atom({ plugin: 'swarm-bridge', key: 'workers' } as const, [] as Worker[], { shape: 'workers-1' })
const seen = atom({ plugin: 'swarm-bridge', key: 'seen' } as const, [] as string[], { shape: 'seen-1' })

// The engine lists what a module stores by reading its source, so each value is named where it is used: here.
export async function getView($: $): Promise<View> { return read($, view) }
export async function getRuns($: $): Promise<Run[]> { return read($, runs) }
export async function getStart($: $): Promise<Action[]> { return read($, start) }
export async function getWorkers($: $): Promise<Worker[]> { return read($, workers) }
export async function getSeen($: $): Promise<string[]> { return read($, seen) }

export async function setView($: $, change: Partial<View>): Promise<void> { await update($, view, v => ({ ...v, ...change })) }
export async function setWorkers($: $, change: (list: Worker[]) => Worker[]): Promise<void> { await update($, workers, change) }
export async function setSeen($: $, ids: string[]): Promise<void> { await update($, seen, () => ids) }

// The poller calls these every few seconds: an unchanged value is not written.
export async function setRuns($: $, list: Run[]): Promise<void> {
  if (JSON.stringify(await read($, runs)) !== JSON.stringify(list)) await update($, runs, () => list)
}
export async function setStart($: $, list: Action[]): Promise<void> {
  if (JSON.stringify(await read($, start)) !== JSON.stringify(list)) await update($, start, () => list)
}
