# Troubleshooting

Start with `doctor`. It checks Python, git, the agents, the test command, the team and the board, and says what to do
about anything missing. `doctor --live` also gives each agent of your team one
tiny turn in an empty folder. The builder has to create a file there, so you see whether it is logged in and may edit.

| You see | Do this |
| --- | --- |
| `Not on PATH: agy` (or `pi`, `claude`) | Install that agent, or choose a team without it: `team claude,pi` |
| `<name> changed no files`, or doctor says it did not create the file | That agent may not edit files without asking, for example because of a company policy. Let another one build: `/swarm-team claude,pi,agy` (lead, builder, reviewer). |
| `<name> failed (exit 1)` | Run that agent once by hand in the same folder. Usually it needs a login or has run out of quota. |
| doctor says no test command was found, or a plan says nothing will be tested | Pass one: `solve --check "npm test" ...`. Without one, nothing is tested and the result never shows READY. |
| `it already failed before the change` | Your tests fail on your last commit, before the agents did anything. The result is still shown. |
| `It does not fit your current files` on apply | You changed the same lines since. Commit or stash, then apply again. Nothing was changed. |
| `Files changed during review` | An agent edited while it was meant to read. Build again, or look at the diff yourself. |
| `Agents need a project to work in` | You started Claude outside a project, for example in your home folder. Your request is kept: `/swarm --in <folder>` starts it there. |
| A run seems stuck | `status` shows the step and how long it has taken. A turn stops after 15 minutes (`SWARM_TURN_SECONDS`). `cancel` stops it now. |
| Uncommitted work is missing in the solve | A solve starts from your last commit. Commit first if the agents should see it. |
| The board is in a synced folder | Set `AGENT_COMM_ROOT` to a local folder. Sync tools can lose or duplicate message files. |

## Where things are kept

| What | Where |
| --- | --- |
| Board | `.agent/comm/` in the repository, or `AGENT_COMM_ROOT` |
| Run state, patches, test logs | `~/.cache/agent-comm/state/swarm/solve/`, or under `AGENT_COMM_STATE` |
| Worktree | Next to your repository: `<repository>-<topic>` |
| Default team | `~/.config/agent-comm/swarm.json`, or `SWARM_CONFIG` |
| Signing key, if you made one | `~/.config/agent-comm/board.key`, or `AGENT_COMM_KEY_FILE` |
