/** Something the user can do now. The core decides. */
export type Action = {
  id: string
  label: string
  key: string
  primary: boolean
  user_only: boolean
  enabled: boolean
  reason: string | null
  note: string | null
  input: string | null
}
/** One solve, as `core/swarm.py status --json` describes it. */
export type Run = {
  topic: string
  title: string
  phase: string
  label: string
  step: string
  seconds: number
  is_running: boolean
  check: string | null
  plan: string | null
  objections: Record<string, string>
  summary?: string
  ready?: boolean
  error: string | null
  team: { name: string; model: string | null; role: string; state: string }[]
  actions: Action[]
  requirements: { met: boolean; text: string }[]
  brief: string | null
}
export type Post = { id: string; ts: string; from: string; to: string[]; type: string; body: string }
export type Worker = { name: string; agentId: string; brief: string; isStopped: boolean }
export type View = {
  isActive: boolean
  pendingDiscard: string
  /** The project chosen with `--in`, and the session folder it was chosen from. */
  folder: string
  from: string
  /** A problem that could not start in this folder, kept until the user names a project. */
  held: string
}

declare module 'claude-code' {
  interface PluginState {
    'swarm-bridge': {
      view: Shaped<View>
      runs: Shaped<Run[]>
      start: Shaped<Action[]>
      workers: Shaped<Worker[]>
      seen: Shaped<string[]>
    }
  }
}
