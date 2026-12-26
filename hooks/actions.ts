// What the user can do with a solve. The slash commands end here.
import { TOPIC_RE, ctx, findProject, refresh, render, swarm } from './core'
import type { $ } from './core'
import { getRuns, getStart, getView, getWorkers, setView } from './state'
import type { Run } from '../types'

const SOLVE_USAGE = 'What would you like to solve? Example: /swarm solve the login page logs people out'
const team = () => (ctx.team ? ['--team', ctx.team] : [])
// How each of the core's actions is run. Text goes over stdin, so nothing in it can turn into an option.
const ARGS: Record<string, (topic: string, extra?: string) => string[]> = {
  demo: () => ['demo', '--background', '--host', 'claude'],
  approve: (t, extra) => ['approve', '--background', '--host', 'claude', ...(extra === '--parallel' ? ['--parallel'] : []), t],
  'approve-parallel': t => ['approve', '--background', '--host', 'claude', '--parallel', t],
  change: t => ['change', t, '--background', '--host', 'claude', '-'],
  say: t => ['say', t, '-'],
  apply: (t, extra) => ['apply', ...(extra === '--anyway' ? ['--anyway'] : []), t],
  discard: t => ['discard', t],
  cancel: t => ['cancel', t],
  answer: t => ['answer', t, '--background', '--host', 'claude', '-'],
  learn: (t, extra) => ['learn', t, ...(extra ? [extra] : [])],
}
const SAID: Record<string, string> = {
  demo: 'A real run on a throwaway project with one bug. Your own files are not involved.',
  solve: 'The agents are on it. The plan comes to you before anything is built.',
  approve: 'Building in a separate worktree. You get the tested and reviewed diff.',
  change: 'Passed on to the agents.',
  say: 'They read it on their next turn.',
  answer: 'Passed on. The plan comes next.',
}

/**
 * The run meant when the user names none: the only unfinished one, or, with none unfinished, the only one that
 * offers the action. More than one is never guessed between.
 */
function unnamed(runs: Run[], id: string): Run | string | undefined {
  const open = runs.filter(r => !['applied', 'discarded'].includes(r.phase))
  const pool = open.length ? open : runs.filter(r => r.actions.some(a => a.id === id))
  if (pool.length < 2) return pool[0] ?? runs[0]
  return `Which one? Name it: ${pool.map(r => r.topic).join(', ')}. See /swarm status.`
}

/**
 * Runs one of the core's actions, only if it is offered now: a slash command must not act on a state that has
 * moved on.
 */
export async function perform($: $, id: string, text = '', topic = ''): Promise<string> {
  const starters = await getStart($)
  const isStart = starters.some(a => a.id === id)
  const runs = await getRuns($)
  const found = isStart ? undefined : topic ? runs.find(r => r.topic === topic) : unnamed(runs, id)
  if (typeof found === 'string') return found
  const run = found
  if (!isStart && topic && !run) return `There is no solve named '${topic}'. See /swarm status.`
  const action = (run ? run.actions : starters).find(a => a.id === id)
  if (!action) return run ? `'${run.topic}' is ${run.label}; ${id} is not possible now.` : 'Nothing here yet. Try /swarm demo.'
  if (!action.enabled) return `Not now: ${action.reason}.`
  if (action.input && !text.trim()) return `${action.input} Add it after the command.`
  if (id === 'solve') return solve($, text)
  if (id === 'diff') return render($, ['board', run!.topic, 'diff'])
  const args = ARGS[id]?.(run?.topic ?? '', text)?.filter(a => a !== '')
  if (!args) return `There is no ${id} here.`
  if (id === 'discard') {
    // Dropped work does not come back, so it takes the same command twice.
    if ((await getView($)).pendingDiscard !== run!.topic) {
      await setView($, { pendingDiscard: run!.topic })
      return `This drops '${run!.topic}' and its result. To confirm: /swarm discard ${run!.topic}`
    }
    await setView($, { pendingDiscard: '' })
  }
  const r = await swarm($, args, action.input ? text.trim() : undefined)
  await refresh($)
  if (!r.ok) return r.err
  if (r.out.startsWith('No swarm') && run?.brief) {
    // Filled in, not sent: the user may want to add to it, or pick another model first.
    const { isFilled } = await $.prompt.fill({ text: run.brief, mode: 'replace' })
    return isFilled ? 'No swarm. Your request is in the prompt; press Enter to give it to Claude.' : r.out.trim()
  }
  const started = /^topic=(\S+)$/m.exec(r.out)?.[1]
  if (id === 'demo' && (await getRuns($)).find(r => r.topic === started)?.phase === 'asking') {
    return `Who should work on it? Choose with /swarm answer ${started} <number or team>.`
  }
  return SAID[id] ?? (r.out.trim() || 'Done.')
}

export async function solve($: $, text: string): Promise<string> {
  const options: string[] = []
  let problem = text.trim()
  for (;;) {
    const m = /^--(omnigent|no-check|(check|team|topic|repo)\s+(?:"([^"]*)"|(\S+)))(?:\s+|$)/.exec(problem)
    if (!m) break
    options.push(...(m[2] ? [`--${m[2]}`, m[3] ?? m[4] ?? ''] : [`--${m[1]}`]))
    problem = problem.slice(m[0].length)
  }
  if (!problem || problem.startsWith('--')) return SOLVE_USAGE
  // The problem goes over stdin, so no character in it can turn into an option or a shell command.
  const r = await swarm($, ['solve', '--background', '--host', 'claude', ...team(), ...options, '-'], problem)
  if (!r.ok) {
    // With --repo the core names the repository at fault, whatever folder this is.
    if (options.includes('--repo')) return r.err
    // Only a folder agents cannot work in is worth asking about; any other reason stands as it is.
    const place = await findProject($, ctx.cwd)
    if (place.ok || !place.err) return r.err
    await setView($, { held: text.trim() })
    return `${place.err} Agents need a project to work in.\n`
      + 'Your request is kept. Name the project and it starts there: /swarm --in <folder>'
  }
  await setView($, { held: '' })
  const topic = /^topic=(\S+)$/m.exec(r.out)?.[1] ?? ''
  if (!TOPIC_RE.test(topic)) return 'It started, but did not say under which name. See /swarm status.'
  await refresh($)
  // With no team saved, the core first asks who should work on it.
  const run = (await getRuns($)).find(r => r.topic === topic)
  if (run?.phase === 'asking') return `${run.summary ?? ''}\n\nAnswer with /swarm answer ${topic} <number or team>`.trim()
  return SAID.solve!
}

/** Points every /swarm command of this session at another project. Returns why it could not, or an empty string. */
export async function workIn($: $, folder: string): Promise<string> {
  const place = await findProject($, folder)
  if (!place.ok) return place.err
  const project = place.out.trim()
  if (project === ctx.cwd) return ''
  // Reports and announcements are read from one board, so leaving it would lose them.
  if ((await getRuns($)).some(r => r.is_running) || (await getWorkers($)).some(w => !w.isStopped)) {
    return `Agents are still working in ${ctx.cwd}. Wait for them, or stop them, before you change project.`
  }
  const { from } = await getView($)
  await setView($, { folder: project, from: from || ctx.cwd, pendingDiscard: '' })
  ctx.cwd = project
  return refresh($)
}

export async function printed($: $, args: string[]): Promise<string> {
  const r = await swarm($, args)
  return (r.out.trim() || r.err).trim()
}
