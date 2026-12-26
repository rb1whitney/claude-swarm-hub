import type { On } from 'claude-code'
import { expect, mock, test } from 'claude-code/testing'

// Stands in for core/*.py: the plugin reaches the world only through `$.process.run`.
// The actions are what core/swarm.py offers in each state; tests/core_contract keeps them equal.
const ACTIONS = {"running": [{"id": "say", "label": "Tell them", "key": "s", "primary": false, "user_only": true, "enabled": true, "reason": null, "note": null, "input": "What should they know?"}, {"id": "cancel", "label": "Cancel", "key": "x", "primary": false, "user_only": true, "enabled": true, "reason": null, "note": null, "input": null}], "planned": [{"id": "approve", "label": "Build it", "key": "b", "primary": true, "user_only": true, "enabled": true, "reason": null, "note": null, "input": null}, {"id": "change", "label": "Change it", "key": "c", "primary": false, "user_only": true, "enabled": true, "reason": null, "note": null, "input": "What should be different?"}, {"id": "discard", "label": "Drop it", "key": "x", "primary": false, "user_only": true, "enabled": true, "reason": null, "note": null, "input": null}], "done": [{"id": "apply", "label": "Apply to my files", "key": "a", "primary": true, "user_only": true, "enabled": true, "reason": null, "note": null, "input": null}, {"id": "diff", "label": "See the diff", "key": "d", "primary": false, "user_only": false, "enabled": true, "reason": null, "note": null, "input": null}, {"id": "change", "label": "Change it", "key": "c", "primary": false, "user_only": true, "enabled": true, "reason": null, "note": null, "input": "What should be different?"}, {"id": "discard", "label": "Drop it", "key": "x", "primary": false, "user_only": true, "enabled": true, "reason": null, "note": null, "input": null}], "stopped": [{"id": "approve", "label": "Build again", "key": "b", "primary": false, "user_only": true, "enabled": false, "reason": "there is no plan yet", "note": null, "input": null}, {"id": "discard", "label": "Drop it", "key": "x", "primary": false, "user_only": true, "enabled": true, "reason": null, "note": null, "input": null}], "start": [{"id": "demo", "label": "Try it on a throwaway project", "key": "t", "primary": true, "user_only": true, "enabled": true, "reason": null, "note": null, "input": null}, {"id": "solve", "label": "Solve a problem", "key": "n", "primary": false, "user_only": true, "enabled": true, "reason": null, "note": null, "input": "What should the agents solve?"}]}
const RUN = {
  topic: 'fix-login-1', title: 'The login page logs people out', phase: 'discussing', label: 'discussing',
  step: 'claude-lead writes the plan', seconds: 75, is_running: true, check: 'npm test', plan: null, objections: {}, error: null,
  team: [{ name: 'claude-lead', model: 'sonnet', role: 'lead', state: 'working' },
    { name: 'pi-builder', model: null, role: 'builder', state: 'waiting' }],
  actions: ACTIONS.running, requirements: [] as { met: boolean; text: string }[], brief: 'The login page logs people out',
}
const PLANNED = { ...RUN, phase: 'planned', label: 'plan ready', is_running: false, step: 'waiting for you',
  plan: '**Goal:** keep the session', objections: { 'agy-reviewer': 'OBJECT the cookie is shared' }, actions: ACTIONS.planned }
const DONE = { ...PLANNED, phase: 'done', label: 'result ready', ready: true, objections: {},
  summary: 'READY: The login page logs people out', actions: ACTIONS.done }
const STOPPED = { ...PLANNED, phase: 'cancelled', label: 'cancelled', plan: null, actions: ACTIONS.stopped }
const ASKING = { ...PLANNED, phase: 'asking', label: 'waiting for your answer', plan: null, objections: {},
  actions: [{ id: 'answer', label: 'Answer', key: 'r', primary: true, user_only: true, enabled: true, reason: null, note: null, input: 'Who?' }] }

type Reply = { exitCode?: number; stdout?: string; stderr?: string }
type Post = { id: string; ts: string; from: string; to: string[]; type: string; body: string }

async function start($: any, on: On, first: object[] = [], reply: (argv: string[]) => Reply | undefined = () => undefined) {
  const seen = {
    runs: first, calls: [] as string[][], stdins: [] as string[], cwds: [] as (string | undefined)[], toasts: [] as string[], sends: [] as any[],
    prompts: [] as string[], spawns: [] as any[], opened: 0, posts: [] as Post[], commands: [] as any[],
  }
  on('command.register', (_, e) => { seen.commands.push([e.name, e.immediate]); return { value: { command: e.name } } })
  on('ui.open', () => { seen.opened += 1; return { value: { isPlaced: true } } })
  on('ui.toast', (_, e) => { seen.toasts.push(e.text); return { value: undefined } })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('process.run', (_, e) => {
    const argv = [...e.argv].slice(2)
    seen.calls.push(argv)
    seen.cwds.push(e.init?.cwd)
    seen.stdins.push(e.init?.stdin ?? '')
    const own = reply(argv)
    let stdout = ''
    if (argv[1] === 'status') stdout = argv.includes('--json') ? JSON.stringify({ root: '/repo/.agent/comm', start: ACTIONS.start, runs: seen.runs }) : 'status text'
    if (argv[1] === 'board') stdout = JSON.stringify(seen.posts)
    if (argv.includes('--background')) stdout = 'topic=fix-login-1\n'
    if (argv[0]?.endsWith('render.py')) stdout = 'drawn'
    return { value: { exitCode: 0, stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false, ...own } }
  })
  on('agent.spawn', (_, e) => { seen.spawns.push(e); return { model: 'test', agentId: `a${seen.spawns.length}` } })
  on('session.send', (_, e) => { seen.sends.push(e); return { isDelivered: true } as never })
  on('prompt.submit', (_, e) => { seen.prompts.push(e.text); return { text: e.text } as never })
  const clock = mock.clock(on)
  await $.session.start({ cwd: '/repo', surface: 'terminal', isInteractive: true })
  const call = (command: string) => (args: string, kind: 'composer' | 'model' = 'composer') =>
    $.command.run({ command, args, origin: { kind }, presentation: 'inline' }) as Promise<{ text: string; isTextDisplayOnly: boolean }>
  const cmd = (args: string, kind: 'composer' | 'model' = 'composer') => call('swarm')(args, kind).then(r => r.text)
  const ran = (name: string) => seen.calls.filter(c => c[1] === name)
  // What render.py was asked to draw, without the command names that always lead.
  const drawn = () => seen.calls.filter(c => c[0]?.endsWith('render.py')).map(c => c.slice(7))
  return { seen, clock, cmd, board: call('swarm-board'), team: call('swarm-team'), ran, drawn }
}

test('nothing runs until the user uses a command', async ($, on) => {
  const { seen, clock } = await start($, on, [RUN])
  await clock.advance(60_000)
  expect(seen.calls.length).toBe(0)
  expect(seen.commands).toEqual([['swarm', true], ['swarm-board', true], ['swarm-team', true]])
})

test('a bare /swarm explains itself', async ($, on) => {
  const { cmd } = await start($, on)
  expect(await cmd('')).toMatch(/swarm demo[\s\S]*swarm-board[\s\S]*swarm-team/)
  expect(await cmd('retro')).toMatch(/now \/swarm-team retro/)
})

test('solve sends the problem over stdin and its options as arguments', async ($, on) => {
  const { seen, cmd } = await start($, on, [RUN])
  expect(await cmd(`solve --check "npm run t" --team claude,pi it's "broken"; $(id)`)).toMatch(/plan comes to you/)
  const i = seen.calls.findIndex(c => c[1] === 'solve')
  expect(seen.calls[i]?.slice(1)).toEqual(
    ['solve', '--background', '--host', 'claude', '--check', 'npm run t', '--team', 'claude,pi', '-'])
  expect(seen.stdins[i]).toBe(`it's "broken"; $(id)`)
  expect(await cmd('solve')).toMatch(/What would you like to solve/)
})

test('the configured team is used', { options: { team: 'pi,claude:haiku' } }, async ($, on) => {
  const { cmd, ran } = await start($, on, [RUN])
  await cmd('solve it')
  expect(ran('solve')[0]).toContain('pi,claude:haiku')
})

test('a finished plan is announced and nothing takes the screen', async ($, on) => {
  const { seen, clock, cmd } = await start($, on, [RUN])
  await cmd('solve it')
  seen.runs = [PLANNED]
  await clock.advance(3000)
  expect(seen.toasts[0]).toMatch(/plan ready: The login page/)
  expect(seen.opened).toBe(0)
  expect(seen.prompts.length).toBe(0)
})

test('with more than one unfinished solve, none is picked for the user', async ($, on) => {
  const { cmd, ran } = await start($, on, [PLANNED, { ...PLANNED, topic: 'other-2' }])
  expect(await cmd('approve')).toMatch(/Which one\? Name it: fix-login-1, other-2/)
  expect(await cmd('discard')).toMatch(/Which one/)
  expect(ran('approve').length + ran('discard').length).toBe(0)
  await cmd('approve other-2')
  expect(ran('approve')[0]).toContain('other-2')
})

test('discard takes the same command twice, with nothing in between', async ($, on) => {
  const { cmd, ran } = await start($, on, [PLANNED])
  expect(await cmd('discard')).toMatch(/To confirm: \/swarm discard fix-login-1/)
  await cmd('status')
  expect(await cmd('discard')).toMatch(/To confirm/)
  expect(ran('discard').length).toBe(0)
  await cmd('discard fix-login-1')
  expect(ran('discard').length).toBe(1)
})

test('a result shows its diff inline and can be applied', async ($, on) => {
  const { cmd, ran, drawn } = await start($, on, [DONE], argv => (argv[1] === 'apply' ? { stdout: 'Applied to /repo' } : undefined))
  expect(await cmd('diff', 'model')).toBe('drawn')
  expect(drawn()).toEqual([['board', 'fix-login-1', 'diff']])
  expect(await cmd('apply')).toBe('Applied to /repo')
  expect(ran('apply').length).toBe(1)
})

test('a solve without a team shows the question instead of a promise', async ($, on) => {
  const asking = { ...ASKING, topic: 'fix-1', summary: 'Who should work on this?\n1. claude: claude only' }
  const { cmd } = await start($, on, [asking], argv => (argv[1] === 'solve' ? { stdout: 'topic=fix-1' } : undefined))
  expect(await cmd('solve it is broken')).toMatch(/Who should work on this[\s\S]*swarm answer fix-1 <number or team>/)
})

test('the name of the run may come first, as status prints it', async ($, on) => {
  const { cmd, ran } = await start($, on, [{ ...ASKING, topic: 'newer-1' }, { ...ASKING, topic: 'older-1' }], argv => (argv[1] === 'answer' ? { stdout: '' } : undefined))
  await cmd('answer older-1 3')
  expect(JSON.stringify(ran('answer')[0])).toMatch(/older-1/)
  expect(await cmd('answer older-1')).toMatch(/Add it after the command/)
})

test('a demo without a team says where to choose one', async ($, on) => {
  const { cmd } = await start($, on, [{ ...ASKING, topic: 'demo-1', actions: [] }], argv => (argv[1] === 'demo' ? { stdout: 'topic=demo-1' } : undefined))
  expect(await cmd('demo')).toMatch(/swarm answer demo-1 <number or team>/)
})

test('one agent instead of a swarm puts the request in the prompt and does not send it', async ($, on) => {
  const filled: string[] = []
  let isFilled = true
  on('prompt.fill', (_, e) => { filled.push(e.text); return { isFilled } as never })
  const { cmd, seen } = await start($, on, [{ ...ASKING, brief: 'it is broken' }],
    argv => (argv[1] === 'answer' ? { stdout: 'No swarm: nobody was started.\n\nit is broken' } : undefined))
  expect(await cmd('answer 1')).toMatch(/press Enter to give it to Claude/)
  expect(filled).toEqual(['it is broken'])
  isFilled = false
  expect(await cmd('answer 1')).toMatch(/nobody was started[\s\S]*it is broken/)
  expect(seen.prompts.length).toBe(0)
})

test('only the user can spend money or change files', async ($, on) => {
  const { cmd, ran } = await start($, on, [PLANNED])
  for (const args of ['solve x', 'demo', 'approve', 'apply', 'discard', 'change x', 'say x', 'answer x', 'cancel', 'worker a b', 'stop a']) {
    expect(await cmd(args, 'model')).toMatch(/must be typed by the user/)
  }
  expect(ran('approve').length + ran('apply').length + ran('solve').length).toBe(0)
  expect(await cmd('status', 'model')).toBe('status text')
})

test('what goes wrong is said in one line', async ($, on) => {
  const { cmd } = await start($, on, [], argv =>
    (argv[1] === 'solve' ? { exitCode: 1, stderr: 'Note: x\nswarm: Not on PATH: agy. Install it.\n' } : undefined))
  expect(await cmd('solve it')).toBe('Not on PATH: agy. Install it.')
})

test('a problem in plain words is solved without the word solve', async ($, on) => {
  const { seen, cmd } = await start($, on, [RUN])
  const problem = 'using my team please review the login page.\ntest the checks'
  expect(await cmd(problem)).toMatch(/plan comes to you/)
  const i = seen.calls.findIndex(c => c[1] === 'solve')
  expect(seen.stdins[i]).toBe(problem)
})

test('a mistyped command or a single word starts nobody', async ($, on) => {
  const { cmd, ran } = await start($, on, [PLANNED])
  expect(await cmd('aprove fix-login-1')).toMatch(/Did you mean \/swarm approve fix-login-1\?/)
  expect(await cmd('stauts')).toMatch(/Did you mean \/swarm status\?/)
  expect(await cmd('slove it now')).toMatch(/Did you mean \/swarm solve it now\?/)
  expect(await cmd('login')).toMatch(/There is no command 'login'/)
  expect(ran('solve').length + ran('approve').length).toBe(0)
})

test('a new problem that starts with a command word says how to ask it', async ($, on) => {
  const { cmd } = await start($, on)
  expect(await cmd('change the login page')).toMatch(/\/swarm solve change the login page/)
})

// `/home` has no commit, `/work/app` is a project.
const inHome = (argv: string[]): Reply | undefined => {
  if (argv[0] !== '-c') return undefined
  return argv[2] === '~/app' || argv[2] === '/work/app' ? { stdout: '/work/app\n' } : { exitCode: 1, stderr: `${argv[2]} is a git repository without a commit.\n` }
}

test('a folder without a project keeps the request until one is named', async ($, on) => {
  let isHome = true
  const { seen, cmd, ran } = await start($, on, [],
    argv => inHome(argv) ?? (argv[1] === 'solve' && isHome ? { exitCode: 1, stderr: 'swarm: /repo has no commit yet. Make one first.' } : undefined))
  const said = await cmd('--check "npm t" fix the login')
  expect(said).toMatch(/without a commit[\s\S]*request is kept[\s\S]*\/swarm --in <folder>/)
  expect(said).not.toMatch(/Make one first/)
  expect(await cmd('--in /nowhere')).toMatch(/without a commit/)
  isHome = false
  expect(await cmd('--in ~/app')).toMatch(/Working in \/work\/app[\s\S]*plan comes to you/)
  expect(ran('solve')[1]).toContain('npm t')
  expect(seen.stdins[seen.calls.findLastIndex(c => c[1] === 'solve')]).toBe('fix the login')
  expect(await cmd('--in ~/app')).toMatch(/Describe a problem/) // started once, not twice
  expect(ran('solve').length).toBe(2)
})

test('one solve can span several repositories', async ($, on) => {
  const { cmd, ran } = await start($, on, [RUN])
  await cmd('--repo ~/app --repo "/work/my infra" unify the accounts')
  expect(ran('solve')[0]?.slice(1)).toEqual(
    ['solve', '--background', '--host', 'claude', '--repo', '~/app', '--repo', '/work/my infra', '-'])
})

test('a wrong --repo is reported as it is, not as a wrong folder', async ($, on) => {
  const { cmd } = await start($, on, [],
    argv => inHome(argv) ?? (argv[1] === 'solve' ? { exitCode: 1, stderr: 'swarm: Directory does not exist: /nope' } : undefined))
  expect(await cmd('--repo /nope fix the login')).toBe('Directory does not exist: /nope')
})

test('a kept request does not start after the user asked for something else', async ($, on) => {
  const { cmd, ran } = await start($, on, [],
    argv => inHome(argv) ?? (argv[1] === 'solve' ? { exitCode: 1, stderr: 'swarm: no commit' } : undefined))
  expect(await cmd('fix the login')).toMatch(/request is kept/)
  expect(await cmd('--in ~/app status')).toMatch(/status text/)
  expect(await cmd('--in ~/app')).toMatch(/Describe a problem/)
  expect(ran('solve').length).toBe(1)
})

test('a project can be named together with the problem', async ($, on) => {
  const { seen, cmd, ran } = await start($, on, [], inHome)
  await cmd('--in ~/app fix the login')
  await cmd('solve --in "~/app" fix it again')
  expect(ran('solve').length).toBe(2)
  expect(seen.cwds[seen.calls.findLastIndex(c => c[1] === 'solve')]).toBe('/work/app')
  await cmd('status')
  expect(seen.cwds.at(-1)).toBe('/work/app')
})

test('the project does not change while agents work, or because the model asks', async ($, on) => {
  const { cmd, ran } = await start($, on, [RUN], inHome)
  expect(await cmd('--in ~/app fix it now')).toMatch(/still working in \/repo/)
  for (const args of ['--in ~/app', 'fix it now']) expect(await cmd(args, 'model')).toMatch(/must be typed by the user/)
  expect(ran('solve').length).toBe(0)
})

test('a status that cannot be read is said, with where to look', async ($, on) => {
  const { cmd } = await start($, on, [], () => ({ exitCode: 1, stderr: 'swarm: Cannot read swarm.json' }))
  expect(await cmd('approve')).toMatch(/Cannot read swarm.json[\s\S]*swarm-team doctor/)
})

test('a worker is briefed, woken by its messages, and its reports wake this session once', { options: { maxWorkers: 1 } }, async ($, on) => {
  const { seen, clock, cmd } = await start($, on)
  const post = (from: string, to: string[], type: string) =>
    seen.posts.push({ id: `00${seen.posts.length + 1}-${from}`, ts: '2026-01-01T10:00:00Z', from, to, type, body: 'SECRET TEXT' })
  post('old', ['claude'], 'done')
  expect(await cmd('worker tester write tests')).toMatch(/tester is working/)
  expect(seen.spawns[0].prompt).toMatch(/Brief: write tests/)
  expect(seen.spawns[0].prompt).toMatch(/core\/comm\.py --root \/repo\/\.agent\/comm read/)
  expect(await cmd('worker second more')).toMatch(/the most you allow/)
  for (const bad of ['claude', 'human', 'Bad']) expect(await cmd(`worker ${bad} x`)).toMatch(/cannot be a worker name/)

  await clock.advance(3000)
  expect(seen.prompts.length + seen.sends.length).toBe(0) // history wakes nobody
  post('claude', ['tester'], 'handoff')
  await clock.advance(3000)
  expect(seen.sends.length).toBe(1)
  post('tester', ['claude'], 'done')
  await clock.advance(3000)
  post('tester', ['claude'], 'done')
  await clock.advance(3000)
  expect(seen.prompts.length).toBe(1)
  expect(seen.prompts[0]).not.toMatch(/SECRET TEXT/)
  expect(await cmd('stop tester')).toMatch(/stops after/)
  expect(await cmd('stop tester')).toMatch(/No worker is active/)
})

test('an action not possible now says why', async ($, on) => {
  const { cmd, ran } = await start($, on, [STOPPED])
  expect(await cmd('approve')).toBe('Not now: there is no plan yet.')
  expect(await cmd('apply')).toMatch(/apply is not possible now/)
  expect(await cmd('approve nope')).toMatch(/no solve named 'nope'/)
  expect(ran('approve').length).toBe(0)
})

test('the board is drawn inline for list, detail, diff and say', async ($, on) => {
  const { seen, board, drawn } = await start($, on, [DONE],
    argv => (argv[1] === 'board' ? { stdout: JSON.stringify([{ topic: 'chat' }]) } : undefined))
  for (const args of ['', '#2', 'chat diff', 'diff chat', 'diff', 'say  two  spaces', '#2 say hi there']) {
    expect((await board(args)).isTextDisplayOnly).toBe(true)
  }
  expect(drawn()).toEqual([['board'], ['board', '2'], ['board', 'chat', 'diff'], ['board', 'chat', 'diff'],
    ['board', 'fix-login-1', 'diff'], ['board', 'chat', 'say', 'two  spaces'], ['board', '2', 'say', 'hi there']])
  expect(seen.opened).toBe(0)
})

test('a post or diff without a topic is not guessed between several', async ($, on) => {
  const { board, drawn } = await start($, on, [DONE, { ...DONE, topic: 'other-2' }],
    argv => (argv[1] === 'board' ? { stdout: JSON.stringify([{ topic: 'chat' }, { topic: 'other-2' }]) } : undefined))
  for (const args of ['diff', 'say hi']) expect((await board(args)).text).toMatch(/Which one/)
  expect(drawn()).toEqual([])
})

test('/swarm-team set passes the team itself to the core', async ($, on) => {
  const { team, ran } = await start($, on)
  await team('set pi,agy')
  expect(ran('team')[0]?.slice(1)).toEqual(['team', '--host', 'claude', 'pi,agy'])
  expect((await team('set')).text).toMatch(/Usage/)
  expect(ran('team').length).toBe(1)
})

test('the model can read the board but not post on it', async ($, on) => {
  const { board, drawn } = await start($, on, [DONE])
  for (const args of ['say hi', 'reply hi', 'chat say hi', 'chat reply 002-pi ok', 'say diff', '--x chat say hi', 'chat --x say hi']) {
    expect((await board(args, 'model')).text).toMatch(/must be typed by the user/)
  }
  expect(drawn()).toEqual([])
  for (const args of ['', 'chat', '#2', 'diff', 'chat diff']) expect((await board(args, 'model')).text).toBe('drawn')
})

test('agent text cannot send escape sequences to the terminal', async ($, on) => {
  const { board } = await start($, on, [], argv => (argv[0]?.endsWith('render.py') ? { stdout: 'hi\u001b]52;c;Zm9v\u0007' } : undefined))
  expect((await board('')).text).toBe('hi]52;c;Zm9v')
})

test('a bare /swarm-team hands the team and models to Claude', async ($, on) => {
  const { team, drawn } = await start($, on, [], argv => (argv[1] === 'capabilities' ? { stdout: 'pi: model-a' } : undefined))
  for (const args of ['', 'compose']) {
    const r = await team(args)
    expect(r.isTextDisplayOnly).toBeUndefined()
    expect(r.text).toMatch(/drawn[\s\S]*pi: model-a[\s\S]*wait[\s\S]*swarm-team save/)
  }
  expect(drawn()).toEqual([['team'], ['team']])
})

test('the model may save a composed team but not change the rest', async ($, on) => {
  const { team, ran } = await start($, on, [PLANNED])
  await team('save strict agy,claude:sonnet', 'model')
  expect(ran('team')[0]?.slice(1)).toEqual(['team', '--host', 'claude', 'save', 'strict', 'agy,claude:sonnet'])
  for (const args of ['delete strict', 'use strict', 'set pi', 'auto on', 'learn', 'doctor --live', 'pi,agy', 'save strict pi --x']) {
    expect((await team(args, 'model')).text).toMatch(/must be typed by the user/)
  }
  expect(ran('team').length).toBe(1)
  expect(ran('learn').length + ran('doctor').length).toBe(0)
  await team('delete strict')
  expect(ran('team').length).toBe(2)
})

test('approve forwards --parallel', async ($, on) => {
  const { cmd, ran } = await start($, on, [PLANNED])
  await cmd('approve --parallel fix-login-1')
  expect(ran('approve')[0]?.slice(1)).toEqual(['approve', '--background', '--host', 'claude', '--parallel', 'fix-login-1'])
})
