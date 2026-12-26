// Everything the plugin knows about the world outside Claude Code goes through core/*.py.
import type { EngineInterface } from 'claude-code'

import { getRuns, setRuns, setStart } from './state'
import type { Action, Run } from '../types'

export type $ = EngineInterface

export const CREW = 'crew' // the board topic that Claude workers report on
export const NAME_RE = /^[a-z][a-z0-9_-]{0,31}$/
export const TOPIC_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/
const CONTROL_RE = /[\u0000-\u0008\u000b-\u001f\u007f-\u009f]/g

// Module variables start over on reload; what must survive one lives in state.ts.
export const ctx = { cwd: '', root: '', team: '', maxWorkers: 3 }

/** Agent text, safe to draw: line breaks stay, escape sequences go. */
export function clean(text: string, limit = 20_000): string {
  const safe = text.replace(CONTROL_RE, '')
  return safe.length > limit ? `${safe.slice(0, limit)}\n[cut]` : safe
}

export function oneLine(text: string, limit: number): string {
  const line = clean(text).split('\n').find(l => l.trim() !== '')?.trim() ?? ''
  return line.length > limit ? `${line.slice(0, limit - 3)}...` : line
}

type Ran = { ok: boolean; out: string; err: string }

async function python($: $, script: string, args: string[], stdin?: string): Promise<Ran> {
  try {
    const r = await $.process.run(['python3', '-B', `${$.plugin.root}/core/${script}`, ...args],
      { cwd: ctx.cwd, stdin, timeoutMs: args.includes('--live') ? 180_000 : 60_000 })
    // The last line is the reason; anything before it is notes.
    const err = r.stderr.trim().split('\n').pop() ?? ''
    return { ok: r.exitCode === 0, out: r.stdout, err: clean(err.replace(/^(swarm|comm\.py): /, ''), 400) }
  } catch {
    return { ok: false, out: '', err: 'python3 did not answer. Swarm needs Python 3.11 or newer on PATH.' }
  }
}

export function swarm($: $, args: string[], stdin?: string): Promise<Ran> {
  return python($, 'swarm.py', args, stdin)
}

/** The core's own drawing of the board or the team, as text for the scrollback. */
export async function render($: $, args: string[]): Promise<string> {
  const r = await python($, 'render.py',
    ['--board-cmd', '/swarm-board', '--swarm-cmd', '/swarm', '--team-cmd', '/swarm-team', ...args])
  return clean(r.ok ? r.out : r.out.trim() || r.err, 90_000).trim()
}

export async function comm($: $, args: string[], stdin?: string): Promise<Ran> {
  if (!ctx.root) await refresh($)
  return python($, 'comm.py', ['--root', ctx.root, ...args], stdin)
}

export function quote(s: string): string {
  return /^[A-Za-z0-9_./~:@%+=-]+$/.test(s) ? s : `'${s.replace(/'/g, `'\\''`)}'`
}

/** The command a worker runs itself, with full paths so it works from any folder. */
export function commCommand($: $): string {
  return `python3 -B ${quote(`${$.plugin.root}/core/comm.py`)} --root ${quote(ctx.root)}`
}

/** Reads where every solve stands. Returns why it could not, or an empty string. */
export async function refresh($: $): Promise<string> {
  const r = await swarm($, ['status', '--json'])
  if (!r.ok) return r.err
  const found = JSON.parse(r.out) as { root: string; runs: Run[]; start?: Action[] }
  ctx.root = found.root
  await setStart($, found.start ?? [])
  const before = await getRuns($)
  await setRuns($, found.runs)
  for (const run of found.runs) {
    if (!run.is_running && before.find(b => b.topic === run.topic)?.is_running) announce($, run)
  }
  return ''
}

/** Agents finished their part and it is the user's turn: say so, without taking the screen. */
function announce($: $, run: Run): void {
  $.ui.toast(`${run.label}: ${oneLine(run.title, 60)}`)
}
