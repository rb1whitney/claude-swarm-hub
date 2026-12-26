# Using the swarm in Claude Code

This guide takes you from a first bug fix to running several problems at once. Every step uses a small practice project,
so nothing of yours is at risk. Allow about 15 minutes. After that, use the same commands in your own repository.

The idea is always the same: **you describe a problem, agents discuss it and bring a plan, you approve it, one agent
builds, another reviews, and you decide whether to keep the result.**

## Before you start

The plugin must be installed ([README](../README.md#install)). Then make the practice project. It has a real bug:
splitting 1000 cents between three people loses a cent.

```sh
mkdir -p ~/swarm-practice/tests && cd ~/swarm-practice
cat > expenses.py <<'E'
"""Track shared expenses. Amounts are in cents."""


def split(amount, people):
    """Each person's share. The shares must add up to the amount."""
    return [amount // people] * people


def report(expenses):
    """One line per expense: name and amount."""
    return "\n".join(f"{name}: {amount / 100:.2f}" for name, amount in expenses)
E
cat > tests/test_expenses.py <<'E'
import unittest

from expenses import report, split


class ExpensesTest(unittest.TestCase):
    def test_even_split(self):
        self.assertEqual(split(900, 3), [300, 300, 300])

    def test_report(self):
        self.assertEqual(report([("Lunch", 1250)]), "Lunch: 12.50")
E
git init -b main && git add . && git commit -m "Expenses"
```

Start `claude` in that folder. Claude Code asks whether you trust the folder; choose yes. Check your setup:

```text
/swarm-team doctor
```

The agents use your own accounts, so each run costs what those agents cost. To keep practice cheap, pick small models. The
order is lead, builder, reviewer, and the choice is saved for all your repositories:

```text
/swarm-team claude:haiku,claude:haiku,claude:haiku
```

Or type `/swarm-team` and describe the team in plain English; Claude saves it. `/swarm-team auto` forgets it, and the next solve asks who should work on it. A solve also asks when you never set a team.

## Workflow 1: fix a bug

1. Describe the problem and what should be true afterwards:

   ```text
   /swarm solve Splitting 1000 cents between 3 people gives 333 each, so one cent disappears. The shares must add up to the full amount.
   ```

   `/swarm status` shows who is working, and `/swarm-board` what they write. You can keep using Claude meanwhile.

2. Add a detail while they talk. Agents read it on their next turn:

   ```text
   /swarm say The extra cents go to the first people in the list.
   ```

3. A toast says when the plan is ready. Read it with `/swarm-board`. It should use your detail.

4. Ask for a change. A new plan comes back:

   ```text
   /swarm change Also raise a ValueError when people is zero or negative, and test it.
   ```

5. Build it: type `/swarm approve`. The builder works in a separate worktree, your tests run, and another agent reviews the diff.

6. Check the result: type `/swarm diff`. The review marks each thing you asked for as met or not met.

7. Keep it: type `/swarm apply`. The change is now in your files but not committed, and the message includes the command to undo it.

8. Look at it with `git diff`, then commit it yourself:

   ```sh
   git add -A && git commit -m "Fix split"
   ```

## Workflow 2: add a feature, with your own test command

Without `--check`, the plugin looks for the usual test command of npm, Cargo, Go, Python and Make projects. The plan
shows which one it will run. To choose it yourself, put the option before the problem:

```text
/swarm solve --check "python3 -m unittest discover -s tests" report() should end with a total line, like "Total: 12.50". An empty list gives "Total: 0.00".
```

Then build, check, apply and commit as in workflow 1.

## Workflow 3: get a second opinion

```text
/swarm solve --no-check Should amounts stay in cents as integers, or move to Decimal? Compare the options and recommend one.
```

Read the plan and the discussion, then drop the run: type `/swarm discard`, then type it again to confirm.

The answer arrives as a plan to build, even when you ask for no code. Nothing is built unless you approve it.

## Workflow 4: work on two problems at once

Start a second `/swarm solve` while the first one runs. With two unfinished runs, name the one you mean, as `/swarm status` prints it: `/swarm approve <name>`.

Apply and commit one result before you apply the other. If both changed the same lines, the second one is refused and your
files stay as they are. Drop it and ask again from your new commit.

## Workflow 5: start in one tool, finish in another

[Claude Code](https://github.com/rb1whitney/claude-swarm-bridge), [pi](https://github.com/rb1whitney/pi-swarm-bridge) and
[Antigravity](https://github.com/rb1whitney/agy-swarm-bridge) each have a plugin, and all three share one board per
repository. With two of them installed, open both in the practice project, start a run in one and approve it in the other.
Both show the same progress.

## Workflow 6: follow along on the board

```text
/swarm-board
```

It lists the topics of this repository inline. `/swarm-board <number or topic>` opens one, and
`/swarm-board say <message>` posts as you.

## Workflow 7: answer before they plan

With no team saved, a solve shows your agents and their models and asks who should work on it. Answer with a number, `none` for no
swarm, or who plans, builds and reviews:

```text
/swarm answer claude,codex
```

If your request leaves something open that only you can decide, the lead asks up to three questions instead of a plan:

```text
/swarm answer The first people in the list get the extra cent. Reject zero people with a clear error.
```

Answer every question, because the agents decide the ones you skip. "You decide" is an answer too. They ask once per run.

## Workflow 8: learn from a run that went wrong

When the review or you send a build back, the team holds a blameless retro and may suggest one lesson with the result. You
do not have to accept it:

| You want to | Do this | What happens |
| --- | --- | --- |
| Skip it | Nothing | The agents never see it |
| Keep it | `/swarm-team learn` | The agents it is for read it on every turn from then on |
| Reword it | Keep it, then edit the file that `/swarm-team retro` names | Your words count from the next turn |
| Drop one you kept | Delete its line in that file | It is gone from the next turn |

Keep a lesson if it would help in other work too. Skip it if it only fits this one change, or if it is wrong: agents follow
a bad lesson as faithfully as a good one. `/swarm-team stats` shows whether first builds go better with lessons.

There is no setting that turns the retro off. It takes one short turn, only when a build was sent back.

## Writing a problem that works

- **Say what "done" means.** The reviewer checks the result against your exact words.
- **Name the files or folder** when you know them.
- **One problem per run.**
- **Commit first if it matters.** Agents start from your last commit and do not see uncommitted changes.

| Instead of | Write |
| --- | --- |
| fix login | After a password reset, users land on the login page. They should land on the dashboard. See `src/auth/`. |
| clean up utils | Split `utils.py` into one module per concern. Behavior must not change; existing tests must pass untouched. |
| improve the Terraform | Dev node pools must use Spot instances and prod regular ones, through one variable. |

For the last one, name the check: `--check "terraform fmt -check -recursive && terraform validate"`.

## Clean up

Drop the runs you did not apply: type `/swarm discard <name>` twice for each. Then delete the practice project:

```sh
rm -r ~/swarm-practice
```

Something not working? See [troubleshooting](troubleshooting.md).
