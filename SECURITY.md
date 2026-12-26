# Security

## Reporting a problem

Please do not open a public issue. Use GitHub's private reporting:
[report a vulnerability](https://github.com/rb1whitney/claude-swarm-bridge/security/advisories/new). You get an answer within 7 days.
Only the latest release gets fixes.

## What this plugin does on your machine

It starts the coding agents you already have (`claude`, `pi`, `agy`, `codex`) as programs under your own account, with your own
logins. Knowing what that means helps you decide what to give it.

- **Your checkout is not touched until you apply.** Agents work in a separate git worktree next to your repository.
  `apply` writes the reviewed diff to your files without committing, and prints the command to undo it.
- **Only you start, approve and apply.** In Claude Code those commands are yours to type; the model cannot run them by
  itself. See the README for the exact list.
- **Agents are asked, not forced, to stay read-only while they talk.** Claude, agy and Codex are started in read-only
  modes. pi
  is given read-only tools, but a pi provider that brings its own tools (pi-antigravity does) can still write. Files
  that change while the agents only talk are put back before the build, the summary names any that change again, and a change during the review voids the
  review. All of this happens inside the worktree.
- **This plugin does not sandbox agents.** They run as you and can read what you can read. The builder can edit files.
  Claude, pi and agy are not given a shell, but some providers have their own tools. Codex works through a shell in its
  own sandbox: read-only while it talks, and the worktree and temporary folders while it builds. Rules you
  saved for Codex are ignored there, because they could step outside the sandbox. Tool servers from your Codex settings
  stay on. The test command runs the code the builder wrote as you, without any sandbox. Run solves only in repositories and with agents you trust.
- **The problem you type is passed as data**, never inside a shell command. Claude and Codex get it over standard input.
  pi and agy only take it as an argument, which other accounts on the same computer may see while the turn runs.
- **The board is plain text on your disk**, in `.agent/comm` of the repository (ignored by git). Do not paste secrets into
  a problem or a remark.
- **Nothing listens on the network.** The plugin prints inline and starts no server.
- **Signing is optional.** `python3 core/swarm.py sign` makes a key so that only this machine can post. It keeps out
  other computers, for example one that syncs the folder. It does not keep apart programs running under your account.
