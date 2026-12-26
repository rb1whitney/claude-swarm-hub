import type { Register } from 'claude-code'

import { perform, printed, solve, workIn } from './actions'
import { NAME_RE, ctx, refresh, render, swarm } from './core'
import type { $ } from './core'
import { addWorker, stopWorker, tick, turnEnded } from './workers'
import { getRuns, getView, getWorkers, setView } from './state'

const POLL_MS = 3000
const IDLE_TICKS = 5 // with nobody working, look only every fifth time
const HELP = `/swarm <problem>            agents discuss it and bring you a plan (same as /swarm solve <problem>)
/swarm --in <folder> ...    work in another project from here on
/swarm --repo <folder> --repo <folder> <problem>   one solve across several repositories; name each one
/swarm demo                 see it work on a throwaway project
/swarm approve [--parallel] build the plan (add --parallel for approved SPLIT workstreams)
/swarm change <what>        change the plan or the result
/swarm say <remark>         tell working agents something
/swarm answer <text>        say who should work on it, or answer what the agents asked
/swarm diff | apply         see the result, keep it
/swarm discard              drop it (type it twice)
/swarm cancel               stop working agents
/swarm status               every solve in this repository
/swarm worker <name> <job>  a Claude worker that reports back; /swarm stop <name>
With more than one unfinished solve, name it first: /swarm approve <name>
/swarm-board                the board; <#|topic> for one, diff, say <message>
/swarm-team                 your team, presets and models; describe a team and Claude saves it
/swarm-team use|set|save|delete|auto|list|retro|learn|capabilities|doctor|stats`

// Subcommands that live under /swarm-team.
const MOVED = ['team', 'retro', 'learn', 'capabilities', 'doctor', 'stats']
const COMMANDS = ['', 'help', 'solve', 'demo', 'approve', 'apply', 'discard', 'cancel', 'diff', 'change', 'say', 'answer',
  'status', 'worker', 'stop']
// These say their own errors, so they run even when the status cannot be read.
const NEEDS_NO_RUNS = ['', 'help', 'status', 'solve', 'demo', 'worker', 'stop']

/** One letter wrong, missing, extra, or two swapped. */
function isTypo(word: string, command: string): boolean {
  if (command.length < 4 || Math.abs(word.length - command.length) > 1) return false
  let i = 0
  while (i < word.length && word[i] === command[i]) i += 1
  const a = word.slice(i)
  const b = command.slice(i)
  return a.slice(1) === b.slice(1) || a.slice(1) === b || a === b.slice(1)
    || (a[0] === b[1] && a[1] === b[0] && a.slice(2) === b.slice(2))
}

type Request = { sub: string; rest: string; reply?: string }

/** What the user meant: a command, or else a problem in plain words. */
function understand(text: string): Request {
  const [, sub = '', rest = ''] = /^(\S*)\s*([\s\S]*)$/.exec(text.trim()) ?? []
  if (COMMANDS.includes(sub) || MOVED.includes(sub)) return { sub, rest }
  // Starting agents costs money, so a slip in a command or a stray word asks first.
  const meant = COMMANDS.find(c => isTypo(sub.toLowerCase(), c))
  const asProblem = `To have agents solve it as a problem: /swarm solve ${text.trim()}`
  if (meant) return { sub, rest, reply: `Did you mean /swarm ${`${meant} ${rest}`.trim()}?\n${asProblem}` }
  if (!rest) return { sub, rest, reply: `There is no command '${sub}'. ${asProblem}\nAll commands: /swarm help` }
  return { sub: 'solve', rest: text.trim() }
}

/** `--in <folder>` in front of a command or a problem, also after `solve`. */
function splitFolder(text: string): { folder: string; text: string } | undefined {
  const m = /^(solve\s+)?--in(?:\s+(?:"([^"]*)"|(\S+)))?(?:\s+([\s\S]*))?$/.exec(text)
  return m ? { folder: m[2] ?? m[3] ?? '', text: `${m[4] ? m[1] ?? '' : ''}${m[4] ?? ''}` } : undefined
}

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

/** Nothing runs in the background until the user has used a command here. Returns why the status cannot be read. */
async function activate($: $): Promise<string> {
  if (!(await getView($)).isActive) await setView($, { isActive: true })
  const broken = await refresh($)
  startTimer($)
  return broken
}

async function run($: $, sub: string, rest: string): Promise<string> {
  const [first = '', ...more] = rest.split(/\s+/)
  // A discard waits only for its own repeat: anything else in between takes it back.
  if (sub !== 'discard') await setView($, { pendingDiscard: '' })
  if (MOVED.includes(sub)) return `/swarm ${sub} is now /swarm-team${sub === 'team' ? '' : ` ${sub}`}${rest ? ` ${rest}` : ''}`
  switch (sub) {
    case '': case 'help': return HELP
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
    case 'discard': case 'cancel': case 'diff': return perform($, sub, '', rest)
    case 'change': case 'say': case 'answer': {
      // The core prints these with the run's name in front, so that form has to work too.
      const runs = await getRuns($)
      if (!runs.length && rest) return `There is no solve here to ${sub} yet. If this is a new problem: /swarm solve ${sub} ${rest}`
      const topic = runs.some(r => r.topic === first) ? first : ''
      return perform($, sub, rest.slice(topic.length).trim(), topic)
    }
    case 'status': return printed($, ['status', '--host', 'claude'])
    case 'worker': return addWorker($, first, more.join(' ').trim())
    case 'stop': return stopWorker($, first)
    default: return HELP
  }
}

/** The forms of /swarm-board that only read. Matched whole, so no extra word or option can slip a post past. */
function isBoardRead(args: string): boolean {
  const topic = '(?!(?:say|reply)(?:\\s|$))[a-z0-9][a-z0-9_-]{0,63}|#?\\d+'
  return new RegExp(`^(?:|diff|(?:${topic})(?:\\s+diff)?|diff\\s+(?:${topic}))$`).test(args)
}

async function board($: $, args: string): Promise<string> {
  // The message stays one argument, so its spacing and line breaks reach the core as typed.
  const post = /^(?:(\S+)\s+)??(say|reply)\s+([\s\S]+)$/.exec(args)
  let words = post ? [post[1], post[2], post[3]].filter((w): w is string => Boolean(w)) : args.split(/\s+/).filter(Boolean)
  // The core wants the topic before diff or say, and takes a number without its '#'.
  if (!post && words[0] === 'diff' && words[1]) words = [words[1], 'diff']
  if (words.length && ['diff', 'say', 'reply'].includes(words[0]!)) {
    const names = words[0] === 'diff'
      ? (await getRuns($)).filter(r => r.actions.some(a => a.id === 'diff')).map(r => r.topic)
      : await topicNames($)
    if (names.length === 0) return words[0] === 'diff' ? 'Nothing here has a diff.' : 'There is no topic to post on yet.'
    if (names.length > 1) return `Which one? /swarm-board <topic> ${words[0]}. Topics: ${names.join(', ')}`
    words = [names[0]!, ...words]
  }
  if (words[0]) words[0] = words[0].replace(/^#(?=\d+$)/, '')
  return render($, ['board', ...words])
}

async function topicNames($: $): Promise<string[]> {
  const r = await swarm($, ['board', '--json'])
  return r.ok ? (JSON.parse(r.out) as { topic: string }[]).map(t => t.topic) : []
}

/** What Claude may do with the team by itself. Any verb or form not listed here is the user's. */
function isOpenTeam(verb: string, args: string[]): boolean {
  switch (verb) {
    case '': case 'compose': case 'list': case 'retro': case 'doctor': return args.length === 0
    case 'capabilities': return args.every(a => !a.startsWith('-'))
    case 'stats': return args.every(a => a === '--here' || a === '--demos')
    // Saving is how a team described in words gets kept.
    case 'save': return args.length >= 2 && NAME_RE.test(args[0] ?? '') && args.every(a => !a.startsWith('-'))
    default: return false
  }
}

/** The current team and what is installed, for Claude to turn the user's words into a saved team. */
async function compose($: $): Promise<string> {
  const team = await render($, ['team'])
  const models = await printed($, ['capabilities'])
  return [
    team,
    models,
    'Ask the user to pick one of the presets above or to describe a team in plain English, and wait for the answer.',
    'Then save it by running: /swarm-team save <name> <agent[:model],...>',
    'Use only agents and models listed above. Save nothing before the user has answered.',
  ].join('\n\n')
}

async function teamCommand($: $, verb: string, args: string[]): Promise<string> {
  const rest = args.join(' ')
  switch (verb) {
    case 'retro': return printed($, ['retro', '--host', 'claude'])
    case 'capabilities': return printed($, ['capabilities', ...(rest ? [rest] : [])])
    case 'stats': return printed($, ['stats', ...['--here', '--demos'].filter(o => args.includes(o))])
    case 'doctor': return printed($, ['doctor', '--host', 'claude', ...(ctx.team ? ['--team', ctx.team] : []), ...(rest === '--live' ? ['--live'] : [])])
    case 'learn': {
      const topic = (await getRuns($)).some(r => r.topic === args[0]) ? args[0]! : ''
      return perform($, 'learn', rest.slice(topic.length).trim(), topic)
    }
    // The core has no `set`: it takes the team itself.
    case 'set':
      return args.length ? printed($, ['team', '--host', 'claude', ...args]) : 'Usage: /swarm-team set <agent[:model],...>'
    // use, save, delete, auto, list, or a team spelled out.
    default: return printed($, ['team', '--host', 'claude', verb, ...args])
  }
}

export const register: Register = (on, options) => {
  const set = (options ?? {}) as { team?: string; maxWorkers?: number }
  ctx.team = set.team?.trim() ?? ''
  ctx.maxWorkers = set.maxWorkers ?? 3

  on('session.start', async ($, e, next) => {
    ctx.cwd = e.cwd
    // immediate: a plan may be waiting while Claude is in the middle of a turn.
    await $.command.register({
      name: 'swarm', immediate: true, argumentHint: '<problem> | --in <folder> | status | approve | apply | help',
      description: 'Have Claude, Antigravity and pi solve a problem together',
    })
    await $.command.register({
      name: 'swarm-board', immediate: true, argumentHint: '[#|topic] [diff | say <msg> | all]',
      description: 'Read what the swarm agents wrote',
    })
    await $.command.register({
      name: 'swarm-team', immediate: true, argumentHint: '[compose | list | use | save | doctor]',
      description: 'See, compose and check the swarm team',
    })
    // A chosen project belongs to the session folder it was chosen from.
    const { folder, from } = await getView($)
    if (folder && from === e.cwd) ctx.cwd = folder
    else if (folder) await setView($, { folder: '', from: '', held: '' })
    if ((await getView($)).isActive) startTimer($) // a reload keeps what the user switched on
    return next(e)
  })

  on('turn.complete', async ($, e, next) => {
    if (!e.agentId) turnEnded()
    return next(e)
  })

  on('command.run', { command: 'swarm' }, async ($, e) => {
    const typed = e.args.trim()
    const [word = ''] = typed.split(/\s+/)
    const isUser = e.origin.kind === 'composer' || e.origin.kind === 'bridge'
    // Reading is open to anyone; everything else spends money or changes files, so only the user may ask for it.
    if (!isUser && !['', 'status', 'diff', 'help'].includes(word)) {
      return { text: `/swarm ${word} must be typed by the user.`, isTextDisplayOnly: true }
    }
    const say = (text: string) => ({ text, isTextDisplayOnly: true as const })
    let broken = await activate($)
    const chosen = splitFolder(typed)
    let where = ''
    let text = typed
    if (chosen) {
      if (!chosen.folder) return say(`Now working in ${ctx.cwd}. To change that: /swarm --in <folder>`)
      const wrong = await workIn($, chosen.folder)
      if (wrong) return say(wrong)
      broken = ''
      where = `Working in ${ctx.cwd}.`
      const { held } = await getView($)
      text = chosen.text || (held && `solve ${held}`)
      // Asking for something else drops the kept request, so it cannot start by surprise later.
      if (chosen.text && held) await setView($, { held: '' })
      if (!text) return say(`${where} Describe a problem with /swarm <problem>.`)
    }
    const { sub, rest, reply } = understand(text)
    if (reply) return say(reply)
    if (broken && !NEEDS_NO_RUNS.includes(sub)) return say(`${broken}\nCheck the setup: /swarm-team doctor`)
    return say(`${where}\n${await run($, sub, rest.trim())}`.trim())
  })

  on('command.run', { command: 'swarm-board' }, async ($, e) => {
    const args = e.args.trim()
    const isUser = e.origin.kind === 'composer' || e.origin.kind === 'bridge'
    // Posting as the user is the user's to do, never the model's.
    if (!isUser && !isBoardRead(args)) return { text: `/swarm-board ${args} must be typed by the user.`, isTextDisplayOnly: true }
    await activate($)
    return { text: await board($, args), isTextDisplayOnly: true }
  })

  on('command.run', { command: 'swarm-team' }, async ($, e) => {
    const [verb = '', ...args] = e.args.trim().split(/\s+/)
    const isUser = e.origin.kind === 'composer' || e.origin.kind === 'bridge'
    if (!isUser && !isOpenTeam(verb, args)) {
      return { text: `/swarm-team ${verb} must be typed by the user.`, isTextDisplayOnly: true }
    }
    const broken = await activate($)
    // learn acts on a run, so it needs the status; the rest say their own errors.
    if (broken && verb === 'learn') return { text: `${broken}\nCheck the setup: /swarm-team doctor`, isTextDisplayOnly: true }
    // The one answer meant for Claude to act on (omit isTextDisplayOnly so Claude receives it).
    if (verb === '' || verb === 'compose') return { text: await compose($) }
    return { text: await teamCommand($, verb, args), isTextDisplayOnly: true }
  })
}
