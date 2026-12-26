# How it works

## One solve

```mermaid
flowchart TB
    You(["You: solve 'problem'"])
    subgraph Core["core/swarm.py, on your machine"]
        Flow["flow: discuss, plan, build, check, review"]
        Tree["git worktree: a copy at your last commit"]
    end
    Board[("Board: .agent/comm, one file per message")]
    Lead["Lead: proposes, then writes the plan"]
    Builder["Builder: edits files in the worktree"]
    Reviewer["Reviewer: checks the plan and the diff"]
    Omni["Omnigent server, optional: keeps agent sessions alive"]
    View["Claude Code: the plan, the discussion and the diff"]

    You -->|"1. problem"| Flow
    Flow -->|"2. brief"| Board
    Flow -->|"3. one turn each"| Lead
    Flow --> Builder
    Flow --> Reviewer
    Flow -.->|"--omnigent"| Omni
    Omni -.-> Lead
    Omni -.-> Builder
    Omni -.-> Reviewer
    Lead -->|"read only"| Tree
    Reviewer -->|"read only"| Tree
    Builder -->|"edits, after you approve"| Tree
    Flow -->|"4. every answer"| Board
    Board -->|"5. thread, plan, result"| View
    View --> You
    You -->|"6. approve, change, apply"| Flow
```

1. **Discuss.** The lead reads the code and proposes a fix. If something is open that only you can decide, it asks you first, once. The others try to break it: they OBJECT with an input and its wrong
   result, or AGREE and name the hardest case they tried. The lead
   writes the final plan, and anyone who objected says whether they still do. Everyone only reads in this phase.
2. **You decide.** You see the plan, open objections, and the command that will test it. Nothing is built before you
   approve. You can also say what to change.
3. **Build.** The test command runs once first, so you know whether it already failed. The builder edits the worktree.
   The tests run again. The reviewer reads the diff next to your request, word for word, marks each requirement met or not met, and answers PASS or CHANGES. A PASS with an unmet requirement counts as CHANGES. On CHANGES or a failing test the builder
   gets two more tries.
4. **You decide again.** If files changed after the review, `apply` names them and stops; ask for the change so it is reviewed, or apply it as it is with `--anyway`. You see the result, the diff, and whether tests and review passed. `apply` writes it to your
   files, uncommitted. `discard` removes the worktree and its branch.

Each agent turn is a separate one-shot command, such as `claude -p` or `pi -p`, and the whole thread so far is part of
its prompt. No session has to stay alive. With `--omnigent`, turns go to sessions on a local
[Omnigent](https://github.com/omnigent-ai) server instead, which keep their memory between turns.

## Who does what

You decide. The first solve shows the agents you have, the models each one lists, and a few ways to start, before any
agent starts. On a machine with Claude Code, Antigravity and Codex:

```text
You have these agents and models (the newest of each; `capabilities` lists all):
  claude  haiku (small), sonnet (medium), opus (large)
  agy     gemini-4-neon-(low|medium|high), claude-opus-5-5-(low|medium|high)
  codex   gpt-6.3-astra, gpt-6.2-sol, gpt-6-luna (billed per use)
  (low|high) means pick one, as in name-high.

A team takes about 7 agent turns for a small fix; one agent takes 1.
You see the plan before anything is built. Some ways to start:
  1. none
     no swarm, for a small, clear fix
  2. claude:sonnet,claude:sonnet,claude:opus
     only claude: sonnet plans and builds, opus reviews
  3. claude:sonnet,agy:gemini-4-neon-medium
     another model writes it: claude plans and reviews, agy builds
  4. claude:sonnet,claude:sonnet,agy:gemini-4-neon-medium
     another model checks it: claude plans and builds, agy reviews
```

Answer with a number, or write your own as `lead,builder,reviewer`, such as `claude:opus,codex:gpt-6.2-sol`. The
lead plans; with two names it also reviews.

These are places to start, not advice: which agent is good at what changes with every model. With `none`, nobody is
started and your request goes back into the prompt, for you to send. Any other answer is kept for all your repositories once
the team has made a plan.
`/swarm-team` changes it, and `/swarm-team auto` makes the next solve ask again. `demo` always asks,
even with a saved team, does not offer `none`, and does not keep your answer. A solve started by a script does not ask: it uses up to three of the agents that
are installed.

For a small bug with a clear request, you probably do not need a team: in [our first comparison](https://github.com/rb1whitney/pi-swarm-bridge/tree/main/bench),
one agent alone was right as often, with far fewer turns. A team is for when the request leaves things open, or being
wrong is expensive.

Which team is best is a question for your own record, not for us. Start small, and add an agent when the record shows it
helps. `/swarm-team stats` compares teams by how often the first build was right and you did not send it back. For a fair
comparison, give two teams the same problem.

Two agents can still be one model: pi and Antigravity also run Claude models. When the builder and the reviewer share
one, `team`, `doctor` and the plan say so. It is a note, and nothing is blocked.

## The blameless retro

When a build is sent back, by the review or by you, the lead gets one more short turn. It is given the facts from the
record and asked what about the way of working let it happen, never which agent is at fault. It may suggest one lesson:

- **For the team**, the lead, the builder or the reviewer: how they work. These go with the team into every repository.
- **For the project**: a lasting fact about the code or what you want. These stay with that repository.

Nothing is learned without you. `/swarm-team learn` keeps the lesson, and doing nothing leaves it out; the
[usage guide](usage.md#workflow-8-learn-from-a-run-that-went-wrong) lists the choices. Kept lessons are given to the
agents they are for on every turn. They are plain text files in `~/.config/agent-comm/lessons/`, at most 20 each, and
yours to edit. They are not in the repository, so a project you clone cannot bring its own. A run without trouble has no
retro and costs nothing extra.

## The record

Every turn is noted with the agent, its model, the job, the seconds it took and whether it worked. Every review is noted
with its verdict and the test result. `/swarm-team stats` adds them up for all repositories on this machine. It stays on this
machine, and it cannot tell what a turn cost, because the agents do not say. An agent that has done few runs has no record
worth comparing yet, and the output says that too.

## Inline views

In Claude Code everything is printed into the conversation: `/swarm-board` lists the topics, shows one, shows a diff and
posts your message. There is no pane, fullscreen screen or other window.

Each run reports what is possible now and why something is not possible yet. A command for an action the run does not
offer at that moment is refused.

## Plain board topics

Not every thread is a solve. Agents can also talk on a plain topic, for example when one asks another to look at a
log. Those topics are listed next to the solves, and you can read them and answer.

## The board

Every message is a file. Any agent that can read and write files can take part, and you can always see what was said.
[core/PROTOCOL.md](../core/PROTOCOL.md) describes the format.
