import type { Register } from 'claude-code'

import { dashboard, perform, printed, reply, solve } from './actions'
import { TOPIC_RE, ctx, current, refresh, show } from './core'
import type { $ } from './core'
import { drawBand, drawPane } from './pane'
import { addWorker, stopWorker, tick, turnEnded } from './workers'
import { getRuns, getView, getWorkers, setView } from './state'

const POLL_MS = 3000
const IDLE_TICKS = 5 // with nobody working, look only every fifth time
const HELP = `/swarm                      open the pane
/swarm solve <problem>      agents discuss it and bring you a plan
/swarm demo                 see it work on a throwaway project
/swarm approve [--parallel] build the plan (add --parallel for approved SPLIT workstreams)
/swarm change <what>        change the plan or the result
/swarm say <remark>         tell working agents something
/swarm answer <text>        say who should work on it, or answer what the agents asked
/swarm diff | apply | discard
/swarm retro                what the team has learned; /swarm learn keeps a suggested lesson
/swarm cancel               stop working agents
/swarm status               every solve in this repository
/swarm team [spec|preset|save|use|list|delete|auto]  manage teams, presets & watch window
/swarm capabilities         the models each agent offers
/swarm stats                how each agent has done so far
/swarm doctor               check the setup
/swarm dashboard [--stop]   the same view in a browser, on this machine only
/swarm worker <name> <job>  a Claude worker that reports back; /swarm stop <name>
/board [topic]              what the agents wrote
/board <topic> say <text>   write on a board topic; reply <id> <text> answers one post`

let ticks = 0
let isPolling = false
let isTimerOn = false

function startTimer($: $): void {
  if (isTimerOn) return
  isTimerOn = true
  $.clock.every(POLL_MS, () => {
    void poll($).catch(() => undefined)
  })
}

async function poll($: $): Promise<void> {
  // A slow disk must not stack polls on top of each other.
  if (isPolling) return
  const isBusy = (await getRuns($)).some(r => r.is_running) || (await getWorkers($)).some(w => !w.isStopped)
  ticks += 1
  if (!isBusy && ticks % IDLE_TICKS !== 0) return
  isPolling = true
  try {
    await tick($)
  } finally {
    isPolling = false
  }
}

/** Nothing runs in the background until the user has used a command here. */
async function activate($: $): Promise<void> {
  if (!(await getView($)).isActive) await setView($, { isActive: true })
  await refresh($)
  startTimer($)
}

async function run($: $, sub: string, rest: string): Promise<string> {
  const [first = '', ...more] = rest.split(/\s+/)
  switch (sub) {
    // Pin the run on screen: with none picked, "the newest" would change when another one starts or ends.
    case '': await show($, (await getView($)).topic || (await current($))?.topic || '', 'overview', true); return 'Swarm pane open. /swarm help lists what you can do.'
    case 'solve': return solve($, rest)
    case 'demo': return perform($, 'demo')
    case 'approve': {
      const tokens = rest.split(/\s+/).filter(Boolean)
      const parallel = tokens.includes('--parallel')
      const topic = tokens.find(t => t !== '--parallel') ?? ''
      return perform($, 'approve', parallel ? '--parallel' : '', topic)
    }
    case 'apply': {
      const tokens = rest.split(/\s+/).filter(Boolean)
      const anyway = tokens.includes('--anyway')
      const topic = tokens.find(t => t !== '--anyway') ?? ''
      return perform($, 'apply', anyway ? '--anyway' : '', topic)
    }
    case 'learn': {
      const topic = (await getRuns($)).some(r => r.topic === first) ? first : ''
      return perform($, 'learn', rest.slice(topic.length).trim(), topic)
    }
    case 'discard': case 'cancel': return perform($, sub, '', rest)
    case 'change': case 'say': case 'answer': {
      // The core prints these with the run's name in front, so that form has to work too.
      const topic = (await getRuns($)).some(r => r.topic === first) ? first : ''
      return perform($, sub, rest.slice(topic.length).trim(), topic)
    }
    case 'dashboard': return dashboard($, rest === '--stop')
    case 'diff': {
      const topic = rest || (await getRuns($)).find(r => r.phase === 'done')?.topic
      if (!topic) return 'Nothing here is finished.'
      await show($, topic, 'diff')
      return 'The diff is in the pane.'
    }
    case 'status': return printed($, ['status', '--host', 'claude'])
    case 'team': return printed($, ['team', '--host', 'claude', ...(rest ? rest.split(/\s+/) : [])])
    case 'capabilities': return printed($, ['capabilities', ...(rest ? [rest] : [])])
    case 'retro': return printed($, ['retro', '--host', 'claude'])
    case 'stats': return printed($, ['stats', ...['--here', '--demos'].filter(o => rest.split(/\s+/).includes(o))])
    case 'doctor': return printed($, ['doctor', '--host', 'claude', ...(ctx.team ? ['--team', ctx.team] : []), ...(rest === '--live' ? ['--live'] : [])])
    case 'worker': return addWorker($, first, more.join(' ').trim())
    case 'stop': return stopWorker($, first)
    case 'help': return HELP
    default: return `There is no /swarm ${sub}. To have agents solve something: /swarm solve ${sub} ${rest}\n\n${HELP}`.trim()
  }
}

// Reading is open to anyone; everything else spends money or changes files, so only the user may ask for it.
const READ_ONLY = ['', 'status', 'diff', 'capabilities', 'retro', 'stats', 'doctor', 'help']

export const register: Register = (on, options) => {
  const set = (options ?? {}) as { team?: string; maxWorkers?: number }
  ctx.team = set.team?.trim() ?? ''
  ctx.maxWorkers = set.maxWorkers ?? 3

  on('session.start', async ($, e, next) => {
    ctx.cwd = e.cwd
    // immediate: a plan may be waiting while Claude is in the middle of a turn.
    await $.command.register({
      name: 'swarm', immediate: true, argumentHint: 'solve <problem> | demo | approve | apply | status | help',
      description: 'Have Claude, Antigravity and pi solve a problem together',
    })
    await $.command.register({
      name: 'board', immediate: true, argumentHint: '[topic]', description: 'Read what the swarm agents wrote',
    })
    if ((await getView($)).isActive) startTimer($) // a reload keeps what the user switched on
    return next(e)
  })

  on('turn.complete', async ($, e, next) => {
    if (!e.agentId) turnEnded()
    return next(e)
  })

  on('command.run', { command: 'board' }, async ($, e) => {
    const [, topic = '', verb = '', words = ''] = /^(\S*)\s*(say|reply)?\s*([\s\S]*)$/.exec(e.args.trim()) ?? []
    if (topic && !TOPIC_RE.test(topic)) return { text: `"${topic}" is not a topic name.`, isTextDisplayOnly: true }
    if (verb) {
      // Posting as the user is the user's to do, never the model's.
      if (e.origin.kind !== 'composer' && e.origin.kind !== 'bridge') return { text: '/board say must be typed by the user.', isTextDisplayOnly: true }
      await activate($)
      const [, id = '', text = ''] = verb === 'reply' ? /^(\S+)\s+([\s\S]+)$/.exec(words.trim()) ?? [] : ['', '', words]
      if (verb === 'reply' && !/^\d{3,}-[a-z][a-z0-9_-]{0,31}$/.test(id)) return { text: 'Say which post: /board <topic> reply <id> <text>', isTextDisplayOnly: true }
      return { text: await reply($, topic, text, id || undefined), isTextDisplayOnly: true }
    }
    await activate($)
    const shown = topic || (await getView($)).topic || (await getRuns($))[0]?.topic || ''
    await show($, shown, 'talk', true)
    return { text: shown ? `Discussion of ${shown} is in the pane.` : 'No discussion yet. Start one: /swarm solve <problem>',
      isTextDisplayOnly: true }
  })

  on('command.run', { command: 'swarm' }, async ($, e) => {
    const [, sub = '', rest = ''] = /^(\S*)\s*([\s\S]*)$/.exec(e.args.trim()) ?? []
    const isUser = e.origin.kind === 'composer' || e.origin.kind === 'bridge'
    if (!isUser && (!READ_ONLY.includes(sub) || rest.includes('--live'))) { // --live costs agent turns
      return { text: `/swarm ${sub} must be typed by the user.`, isTextDisplayOnly: true }
    }
    await activate($)
    return { text: await run($, sub, rest.trim()), isTextDisplayOnly: true }
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (e.props.hasSurvey) return next(e)
    return (await drawBand($, e)) ?? next(e)
  })

  on('ui.render', { component: 'Pane', requestId: 'swarm' }, ($, e) => drawPane($, e))
}
