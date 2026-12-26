# Swarm Bridge for Claude Code

**Give one problem to Claude, pi, Antigravity and Codex together.** They agree on a plan, you approve it, one builds it in a
separate worktree, another reviews it, and you apply the tested diff. All of it happens inline in your chat: no side
panes, no fullscreen screens, no other windows.

[![ci](https://github.com/rb1whitney/claude-swarm-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/rb1whitney/claude-swarm-bridge/actions/workflows/ci.yml)
[![license](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

## Why

One model has blind spots. Three that look at the same code from different vendors catch more, and a plan you approve
before any code is written costs less than a diff you throw away. Your files stay as they are until you say otherwise.

## Install

```text
/plugin install swarm-bridge --marketplace rb1whitney/claude-swarm-bridge
```

You need Claude Code 2.1.353 or newer, Python 3.11 or newer, git, and at least one more agent:
[pi](https://github.com/earendil-works/pi), [Antigravity](https://antigravity.google) (`agy`) or
[Codex](https://developers.openai.com/codex/cli) (`codex`). With Claude alone it still works; Claude then plays every role.

It is tested on Linux with every change. macOS likely works too: it ran on a MacBook, and the tests run there weekly.

## First run in 60 seconds

```text
/swarm demo
```

This makes a throwaway project with one bug and asks which of your agents should fix it. Type `/swarm answer 1` to use
only Claude, or pick another team. The agents use your own accounts. `/swarm status` shows who is working. After about
a minute a toast says the plan is ready; read it with `/swarm-board`, then `/swarm approve`. A minute later
`/swarm diff` shows the result. Nothing in your own repository is involved.

Then, on your own code:

```text
/swarm the 10% discount comes out wrong in checkout
```

The first solve shows your agents and asks who should work on it. Type a number, or `none` for no swarm.

To choose for every solve, type `/swarm-team`. It shows your team, the presets and the installed models. Pick a preset or
describe a team in plain English, and Claude saves it. `/swarm-team claude:opus,pi,agy` sets the lead, the builder and
the reviewer directly.

Next, fix a real bug: **[the usage guide](docs/usage.md)** walks through eight workflows on a small practice project, from a
bug fix to several runs at once.

## What you see

| Where | What |
| --- | --- |
| Your scrollback | What each command prints: status, the board, the diff. |
| A toast | When it is your turn. It costs no model turn. |

## Commands

| Command | What it does |
| --- | --- |
| `/swarm` or `/swarm help` | List the commands |
| `/swarm <problem>` or `/swarm solve <problem>` | Agents discuss it and bring you a plan |
| `/swarm --in <folder> [problem]` | Work in another project from here on; also starts a request that was kept |
| `/swarm --repo <folder> --repo <folder> <problem>` | One solve across several repositories; name each one |
| `/swarm demo` | Watch a whole run on a throwaway project |
| `/swarm approve` | Build the plan |
| `/swarm change <what>` | Change the plan or the result |
| `/swarm say <remark>` | Tell working agents something; they read it on their next turn |
| `/swarm diff` | Look at the result |
| `/swarm apply` | Put the result in your files, uncommitted |
| `/swarm discard` | Drop the run, its worktree and its branch; type it twice |
| `/swarm cancel` | Stop working agents |
| `/swarm status` | Every solve in this repository |
| `/swarm answer <text>` | Say who should work on it, or answer what the agents asked |
| `/swarm worker <name> <job>` | Start a Claude worker that reports back on the board; `/swarm stop <name>` ends it |
| `/swarm-board [#\|topic]` | List the board, or read one topic |
| `/swarm-board diff`, `/swarm-board say <message>` | See a diff; post as you |
| `/swarm-team` or `/swarm-team compose` | Current team, presets and models; describe a team and Claude saves it |
| `/swarm-team use\|set\|save\|delete\|auto\|list` | Manage saved teams |
| `/swarm-team capabilities [agent]` | List the models each installed agent offers |
| `/swarm-team retro` | What the team has learned, and the lessons it suggests |
| `/swarm-team learn` | Keep a suggested lesson; every agent follows it from then on |
| `/swarm-team stats [--here]` | How each agent has done so far: turns, time, failures, reviews |
| `/swarm-team doctor` | Check the setup |

With more than one unfinished solve, name the one you mean: `/swarm approve <name>`. Nothing is picked for you.

`solve` takes options before the problem: `--team claude:haiku,pi,agy`, `--check "npm test"`, `--no-check`, `--omnigent`.

Only you can run the commands that start agents or change files. When Claude itself tries `/swarm solve`, `approve` or
`apply`, it is told to ask you. Claude may still read status, plans and discussions, save a team you described, and
suggest `/swarm` when it fits.

## How it works

The lead proposes a fix, the others agree or object, the lead writes the plan, and you approve or change it. The builder
then works in a git worktree at your last commit, the project's tests run, and the reviewer checks the diff. Failing
tests or review findings go back to the builder up to twice. [docs/how-it-works.md](docs/how-it-works.md) has the details
and a diagram.

The agents talk on a board: one Markdown file per message in `.agent/comm/` of your repository. Any agent that can read
files can take part, and you can read every word. The same board works from
[Antigravity](https://github.com/rb1whitney/agy-swarm-bridge) and [pi](https://github.com/rb1whitney/pi-swarm-bridge).

## Configuration

| Setting | Default | What it does |
| --- | --- | --- |
| Team (plugin option) | Picked from what is installed | Lead, builder and reviewer, as `agent[:model]` |
| Most workers at once (plugin option) | 3 | Limit for `/swarm worker` |
| `SWARM_TEAM` | | Same as Team, for one shell |
| `SWARM_TURN_SECONDS` | 900 | Longest time one agent turn may take |
| `SWARM_CHECK_SECONDS` | 1800 | Longest time the test command may take |
| `AGENT_COMM_ROOT` | `.agent/comm` of the repository | Where the board lives |
| `AGENT_COMM_STATE` | `~/.cache/agent-comm/state` | Run state and patches |

Claude gets the `sonnet` model unless you name one. The other agents use their own defaults. Choose cheaper models for
long sessions, for example `claude:haiku,pi,agy:gemini-helium-medium`.

## Troubleshooting

`/swarm-team doctor` checks everything and says what to fix. `/swarm-team doctor --live` also gives each agent of
your team one tiny turn, to see that it is logged in and that the builder may edit files.
More in [docs/troubleshooting.md](docs/troubleshooting.md).

## Update

```sh
claude plugin marketplace update claude-swarm-bridge
claude plugin update swarm-bridge@claude-swarm-bridge
```

Then restart Claude Code.

## Uninstall

```text
/plugin uninstall swarm-bridge
```

Boards stay in `.agent/comm/` of each repository, and run state in `~/.cache/agent-comm/`. Delete them if you like.

## Security

Agents run as you, with your logins, in a worktree next to your repository. Your checkout changes only when you apply.
[SECURITY.md](SECURITY.md) says what is and is not protected, including how pi providers that bring their own tools are
handled.

## Development

```sh
python3 -B -m unittest discover -s core/tests
claude plugin validate .
claude plugin test .
claude --plugin-dir .
```

`core/` is the same in all three plugins and works on its own: `python3 core/swarm.py --help`. See
[CONTRIBUTING.md](CONTRIBUTING.md).

## Credit

The idea comes from the swarm in Google Antigravity. Geneviève Huskens, Staff DevRel Engineer at Google DeepMind, talks
about it in [How Google DeepMind Engineers Work With Coding Agents](https://www.youtube.com/watch?v=GAsBsy2cXGk) on Beyond
Coding. This project is independent: it is not made or endorsed by Google, Anthropic or the pi project.

## License

[Apache-2.0](LICENSE)
