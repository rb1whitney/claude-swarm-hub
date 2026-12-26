// The pane: what is going on, what the agents say, and the buttons for the user's next step.
import type { Args } from 'claude-code'

import { ack, perform, reply } from './actions'
import { CREW, clean, current, oneLine, show, since } from './core'
import type { $ } from './core'
import { getDiff, getError, getPosts, getRuns, getStart, getTopics, getView, getWorkers, setView } from './state'
import type { Action, Run, Tab } from '../types'

const DOT: Record<string, string> = { working: '●', waiting: '○', stopped: '·', blocked: '!' }

/** Buttons have no reply line of their own, so their answer is a toast. */
async function tell($: $, work: Promise<string>): Promise<void> {
  $.ui.toast(clean(await work, 300))
}

export async function drawPane($: $, e: Args<'ui.render'> & { component: 'Pane' }) {
  const { Box, Button, Input, Text } = $.ui.resolve(e)
  const { topic, tab } = await getView($)
  const run = topic === CREW ? undefined : await current($)
  const problem = await getError($)
  if (problem) {
    return (
      <Box flexDirection="column" gap="sm">
        <Text color="error">{problem}</Text>
        <Text dimColor>/swarm doctor shows what is missing.</Text>
      </Box>
    )
  }
  if (!run && !topic) {
    return (
      <Box flexDirection="column" gap="sm">
        <Text bold>One problem, several agents</Text>
        <Text>They agree on a plan, you approve it, one builds and another reviews. Your files stay as they are until you apply the result.</Text>
        <Text dimColor>/swarm solve the login page logs people out</Text>
        {buttons($, e, await getStart($), '')}
        {await topicList($, e, '')}
      </Box>
    )
  }
  const others = (await getRuns($)).filter(r => r.topic !== run?.topic && !['applied', 'discarded'].includes(r.phase))
  const tabs: [Tab, string][] = [['overview', 'Overview'], ['talk', 'Discussion']]
  if (run?.actions.some(a => a.id === 'diff')) tabs.push(['diff', 'Diff'])
  return (
    <Box flexDirection="column" gap="sm">
      <Box flexDirection="column">
        <Text bold>{run ? run.title : 'Workers'}</Text>
        {run && <Text dimColor>{run.label} · {since(run.seconds)} · {run.topic}</Text>}
      </Box>
      {run && (
        <Box gap="md">
          {tabs.map(([id, label], idx) => (
            <Button key={`tab-${id}`} label={`${idx + 1} ${label}`} hotkey={String(idx + 1)} plain dimColor={id !== tab}
              onPress={() => show($, run.topic, id, true)} />
          ))}
        </Box>
      )}
      {/* Only this part scrolls: a long plan must not push the buttons out of sight. */}
      <Box flexDirection="column" overflowY="scroll" paddingRight={3}>
        {run && tab === 'overview' && (await overview($, e, run))}
        {run && tab === 'diff' && (await diffView($, e))}
        {(!run || tab === 'talk') && (await talk($, e))}
      </Box>
      {run && tab === 'talk' && !['applied', 'discarded', 'done', 'failed', 'cancelled'].includes(run.phase) && (
        <Input key="talk-say" label="Reply" placeholder="tell the agents something" submitLabel="send"
          onSubmit={text => tell($, perform($, 'say', text, run.topic))} />
      )}
      {run && (await nextStep($, e, run))}
      {!run && topic !== CREW && (
        <Input key="post" label="Write here" placeholder="everyone on this topic reads it" submitLabel="post"
          onSubmit={text => tell($, reply($, topic, text))} />
      )}
      {others.length > 0 && (
        <Box flexDirection="column">
          <Text dimColor>Also here (keys 4-8 switch threads)</Text>
          {others.slice(0, 5).map((r, i) => (
            <Button key={`run-${r.topic}`} hotkey={String(4 + i)} plain onPress={() => show($, r.topic, 'overview', true)}>
              {4 + i} {oneLine(r.title, 56)} <Text dimColor>{r.label}</Text>
            </Button>
          ))}
        </Box>
      )}
      {await topicList($, e, topic, 4 + Math.min(others.length, 5))}
    </Box>
  )
}

/** Plain board threads between agents, the ones no solve owns. */
async function topicList($: $, e: Args<'ui.render'> & { component: 'Pane' }, topic: string, startKey = 4) {
  const { Box, Button, Text } = $.ui.resolve(e)
  const plain = (await getTopics($)).filter(t => !t.is_run && t.topic !== topic && t.topic !== CREW)
  if (plain.length === 0) return undefined
  return (
    <Box flexDirection="column">
      <Text dimColor>Board topics</Text>
      {plain.slice(0, 5).map((t, i) => {
        const key = startKey + i <= 9 ? String(startKey + i) : undefined
        return (
          <Button key={`topic-${t.topic}`} hotkey={key} plain onPress={() => show($, t.topic, 'talk', true)}>
            {key ? `${key} ` : ''}{t.topic} <Text dimColor>{t.posts} posts{t.lead ? `, lead ${t.lead}` : ''}{t.untrusted ? `, ${t.untrusted} unsigned` : ''}</Text>
          </Button>
        )
      })}
    </Box>
  )
}

/** The core's actions as buttons and fields, in its order. One that is not possible now says why when pressed. */
function buttons($: $, e: Args<'ui.render'> & { component: 'Pane' }, offered: Action[], topic: string) {
  const { Box, Button, Input } = $.ui.resolve(e)
  const pressable = offered.filter(a => !a.input)
  const fields = offered.filter(a => a.input && a.enabled)
  return (
    <Box flexDirection="column" gap="sm">
      <Box gap="sm">
        {pressable.map(a => (
          <Button key={a.id} label={a.enabled ? a.label : `${a.label} (${a.reason})`} hotkey={a.key}
            autoFocus={a.primary && a.enabled ? true : undefined}
            variant={a.primary ? 'primary' : 'secondary'} dimColor={!a.enabled || a.id === 'discard' || a.id === 'cancel'}
            onPress={() => (a.enabled ? tell($, perform($, a.id, '', topic)) : $.ui.toast(`Not now: ${a.reason}.`))} />
        ))}
      </Box>
      {fields.map(a => (
        <Input key={a.id} label={a.label} placeholder={a.input?.toLowerCase().replace(/\?$/, '') ?? ''} submitLabel="send"
          onSubmit={text => tell($, perform($, a.id, text, topic))} />
      ))}
    </Box>
  )
}

async function overview($: $, e: Args<'ui.render'> & { component: 'Pane' }, run: Run) {
  const { Box, Markdown, Text } = $.ui.resolve(e)
  return (
    <Box flexDirection="column" gap="sm">
      <Box flexDirection="column">
        {run.team.map(m => (
          <Text dimColor={m.state !== 'working'}>
            {DOT[m.state] ?? '○'} {m.name}{m.model ? ` (${m.model})` : ''}
          </Text>
        ))}
      </Box>
      {run.phase === 'planned' && <Markdown text={clean(run.plan ?? '')} />}
      {run.phase === 'asking' && <Text>{clean(run.summary ?? '')}</Text>}
      {run.phase === 'done' && (
        <Text color={run.ready ? 'success' : 'warning'}>
          {clean(run.summary ?? '').split('\n').filter(l => !/^- (See|Keep|Change|Drop) it/.test(l)).join('\n')}
        </Text>
      )}
      {run.phase === 'applied' && <Text color="success">In your files, not committed.</Text>}
      {!run.is_running && run.error && <Text color="error">{clean(run.error, 500)}</Text>}
      {(run.requirements ?? []).length > 0 && (
        <Box flexDirection="column">
          <Text bold>What the request asked for</Text>
          {run.requirements.map(q => (
            <Text><Text color={q.met ? 'success' : 'error'}>{q.met ? 'met' : 'not met'}</Text> {clean(q.text, 300)}</Text>
          ))}
        </Box>
      )}
      {run.brief && (
        <Box flexDirection="column">
          <Text bold>The request, word for word</Text>
          <Text dimColor>{clean(run.brief, 3000)}</Text>
        </Box>
      )}
    </Box>
  )
}

/** What the user can do now, as the core offers it. Always in sight, whatever the part above holds. */
async function nextStep($: $, e: Args<'ui.render'> & { component: 'Pane' }, run: Run) {
  const { Box, Progress, Text } = $.ui.resolve(e)
  return (
    <Box flexDirection="column" gap="sm">
      {run.is_running && <Progress label={run.step} />}
      {run.phase === 'planned' && Object.entries(run.objections ?? {}).map(([name, text]) => (
        <Text color="warning">Still objects, {name}: {oneLine(text.replace(/^\W*OBJECT\W*/, ''), 300)}</Text>
      ))}
      {run.phase === 'planned' && (
        <Text dimColor>{run.check ? `Will be tested with: ${run.check}` : 'No test command found, so nothing will be tested.'}</Text>
      )}
      {run.actions.filter(a => a.enabled && a.note).map(a => <Text color="warning">{a.note}</Text>)}
      {run.actions.length === 0 ? <Text dimColor>Next: /swarm solve what is wrong</Text> : buttons($, e, run.actions, run.topic)}
    </Box>
  )
}

async function talk($: $, e: Args<'ui.render'> & { component: 'Pane' }) {
  const { Box, Button, Markdown, Text } = $.ui.resolve(e)
  const list = await getPosts($)
  const { topic } = await getView($)
  const team = topic === CREW ? await getWorkers($) : []
  const isRun = (await getRuns($)).some(r => r.topic === topic)
  return (
    <Box flexDirection="column" gap="sm">
      {team.map(w => <Text dimColor={w.isStopped}>{w.isStopped ? '·' : '●'} {w.name}: {oneLine(w.brief, 70)}</Text>)}
      {list.length === 0 && <Text dimColor>Nobody has written anything yet.</Text>}
      {list.slice(-30).map(m => (
        <Box flexDirection="column">
          <Box gap="sm">
            <Text bold>{m.from} <Text dimColor>{m.ts.slice(11, 16)} {m.type}</Text></Text>
            {/* Answering goes through the prompt, so the user sees and can edit what is sent. */}
            {m.from !== 'human' && topic && (
              <Button key={`reply-${m.id}`} label="Reply" plain dimColor
                onPress={() => $.prompt.fill({ text: isRun ? `/swarm say ` : `/board ${topic} reply ${m.id} `, mode: 'replace' })} />
            )}
            {m.from !== 'human' && topic && !isRun && m.type !== 'ack' && (
              <Button key={`ack-${m.id}`} label="Seen" plain dimColor onPress={() => tell($, ack($, topic, m.id))} />
            )}
          </Box>
          <Markdown text={clean(m.body, 3000)} />
        </Box>
      ))}
    </Box>
  )
}

async function diffView($: $, e: Args<'ui.render'> & { component: 'Pane' }) {
  const { Box, Code, Text } = $.ui.resolve(e)
  const files = (await getDiff($)).split(/^(?=diff --git )/m).filter(part => part.trim())
  return (
    <Box flexDirection="column" gap="sm">
      {files.length === 0 && <Text dimColor>No changes.</Text>}
      {files.map(part => {
        const at = part.search(/^@@ /m)
        return (
          <Box flexDirection="column">
            <Text bold>{/^diff --git a\/.* b\/(.*)$/m.exec(part)?.[1] ?? 'change'}</Text>
            {at < 0 ? <Text dimColor>{/^(GIT )?binary/im.test(part) ? 'binary file' : oneLine(part, 200)}</Text>
              : <Code format="diff" source={part.slice(at)} />}
          </Box>
        )
      })}
    </Box>
  )
}

/** One line above the prompt while agents work or wait for the user, for when the pane is closed or does not fit. */
export async function drawBand($: $, e: Args<'ui.render'> & { component: 'AbovePrompt' }) {
  const run = (await getRuns($)).find(r => r.is_running || ['asking', 'planned', 'done'].includes(r.phase))
  if (!run || !(await getView($)).isActive) return undefined
  const { Box, Button, Text } = $.ui.resolve(e)
  const title = oneLine(run.title, 36)
  return (
    <Box gap="sm">
      <Text color={run.is_running ? undefined : 'success'} dimColor={run.is_running}>
        swarm: {run.is_running ? `${run.step} (${since(run.seconds)})` : `${run.label}: ${title}`}
      </Text>
      <Button key="open" label="Open" onPress={() => show($, run.topic)} />
      {!run.is_running && (
        <Button key="hide" label="Hide" dimColor role="dismiss"
          onPress={() => setView($, { isActive: false })} />
      )}
    </Box>
  )
}
