#!/usr/bin/env python3
"""Give one problem to several coding agents: they discuss it, you approve the plan, one builds, another reviews.

Every command works on the repository you are in. Nothing touches your checkout until you run `apply`.
"""

import argparse
import concurrent.futures
import contextlib
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agents  # noqa: E402
import comm  # noqa: E402
import env  # noqa: E402
import flow  # noqa: E402
import record  # noqa: E402
import retro  # noqa: E402

VERSION = "0.1.0"
HOSTS = ("claude", "pi", "agy", "terminal")
ACTIVE = ("discussing", "revising", "building")
LABELS = {
    "discussing": "discussing", "asking": "waiting for your answer",
    "revising": "changing the plan", "planned": "plan ready", "building": "building",
    "done": "result ready", "failed": "stopped", "cancelled": "cancelled", "applied": "applied",
    "discarded": "discarded",
}
BRIEF = "brief.md"  # the problem word for word, beside the thread, so a review checks the request and not a retelling
START_GRACE = 15  # seconds a background run may take to lock its topic before it counts as interrupted

DEMO = {
    "README.md": "# Demo shop\n\nA tiny project with one bug, made by `swarm demo`.\n",
    "shop.py": ('"""Prices are in cents."""\n\n\ndef total(prices, discount_percent=0):\n'
                '    """Sum of the prices after a percentage discount."""\n'
                "    return sum(prices) - discount_percent\n"),
    "tests/test_shop.py": ("import unittest\n\nfrom shop import total\n\n\nclass TotalTest(unittest.TestCase):\n"
                           "    def test_no_discount(self):\n        self.assertEqual(total([500, 250]), 750)\n\n"
                           "    def test_ten_percent_off(self):\n"
                           "        self.assertEqual(total([1000, 1000], 10), 1800)\n\n\n"
                           "if __name__ == \"__main__\":\n    unittest.main()\n"),
}
DEMO_PROBLEM = "The 10% discount comes out wrong: total([1000, 1000], 10) should be 1800."


class Cancelled(comm.CommError):
    pass


# --- saved runs ----------------------------------------------------------------------------------

def _path(topic):
    comm._check(comm._match(comm.TOPIC_RE, topic), f"invalid topic {topic!r}")
    return env.state_dir() / f"{topic}.json"


def _lock_holder(topic):
    """Pid of the process working on this topic, or None. The lock says it is alive; the file says who."""
    try:
        with open(_path(topic).with_suffix(".lock"), encoding="utf-8") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return int(lock.read().strip() or 0)
    except (FileNotFoundError, ValueError):
        pass
    return None


def is_running(state):
    if _lock_holder(state["topic"]) is not None:
        return True
    return state["phase"] in ACTIVE and time.time() - state["updated"] < START_GRACE


def load(topic, out=print):
    path = _path(topic)
    if not path.is_file():
        raise comm.CommError(f"There is no solve named '{topic}'. See what there is with: status")
    state = comm._read_json(path)
    return flow.Flow(state, path, agents.backend(state["backend"], state["sessions"]), out)


def runs(root, everywhere=False):
    found = []
    for path in env.state_dir().glob("*.json"):
        try:
            state = comm._read_json(path)
        except comm.CommError as exc:
            print(f"swarm: skipping {path.name}: {exc}", file=sys.stderr)
            continue
        # Other tools may keep runs in this folder; a run of ours always has a title.
        if isinstance(state, dict) and "title" in state and (everywhere or state["root"] == str(root)):
            found.append(state)
    return sorted(found, key=lambda s: s["started"], reverse=True)


def pick(args, phases, what, running_ok=False):
    """The topic the user named, or the only one it can be."""
    if getattr(args, "topic", None):
        return load(args.topic)
    fitting = [
        s for s in runs(env.board_root(args.cwd))
        if (phases is None or s["phase"] in phases) and (running_ok or not is_running(s))
    ]
    if not fitting:
        raise comm.CommError(f"Nothing here is {what}.")
    if len(fitting) > 1:
        choices = "\n".join(f"  {i}. {s['topic']} — {s['title']}" for i, s in enumerate(fitting[:10], 1))
        raise comm.CommError(f"Which one?\n{choices}")
    return load(fitting[0]["topic"])


def _topic_and_text(args, phases, what, running_ok=False):
    """Split optional leading topic from free text; auto-pick sole matching run when topic omitted."""
    raw = list(getattr(args, "text", []) or [])
    if getattr(args, "topic", None):
        if comm._match(comm.TOPIC_RE, args.topic) and _path(args.topic).is_file():
            run = load(args.topic)
        else:
            raw = [args.topic, *raw]
            args.topic = None
            run = pick(args, phases, what, running_ok=running_ok)
    else:
        run = pick(args, phases, what, running_ok=running_ok)
    text = sys.stdin.read() if raw == ["-"] else " ".join(raw)
    return run, text.strip()


def action(id_, label, key, **more):
    # Only reading the diff is left to the model; everything else spends the user's money or changes their files.
    return {"id": id_, "label": label, "key": key, "primary": False, "user_only": id_ != "diff", "enabled": True,
            "reason": None, "note": None, "input": None, **more}


START = [action("demo", "Try it on a throwaway project", "t", primary=True),
         action("solve", "Solve a problem", "n", input="What should the agents solve?")]


def actions(state, running):
    """What the user can do with this run now. Every plugin draws this list and nothing else."""
    phase = state["phase"]
    discard = action("discard", "Drop it", "x")
    change = action("change", "Change it", "c", input="What should be different?")
    if running:
        return [action("say", "Tell them", "s", input="What should they know?"), action("cancel", "Cancel", "k")]
    if phase == "asking":
        ask = "Choose a number, preset, or team:" if state.get("choosing") else "What should they know?"
        return [action("answer", "Answer", "r", primary=True, input=ask), discard]
    lesson = state.get("lesson")
    # The suggestion is the note, so every screen shows it, and doing nothing leaves it out.
    learn = [action("learn", "Keep the lesson", "l", note=retro.suggestion(lesson))] if lesson else []
    if phase == "planned":
        note = env.same_model(state.get("team") or [])
        out = [action("approve", "Build it", "b", primary=True, note=note)]
        if state.get("split"):
            out.append(action("approve-parallel", "Build in parallel", "p"))
        return [*out, change, discard]
    if phase == "done":
        ready = (
            state.get("review") == "PASS"
            and state.get("check_exit") in (0, None)
            and not state.get("outside_scope")
        )
        note = ("reviewed, no tests configured" if (ready and state.get("check_exit") is None)
                else None if ready
                else "the tests, scope, or review did not pass; look at the diff first")
        return [action("apply", "Apply to my files", "a", primary=ready, note=note),
                action("diff", "See the diff", "d"), change, *learn, discard]
    if phase in ("applied", "discarded"):
        return learn
    # Failed, cancelled or interrupted: a build can go again from the plan, talking cannot be resumed.
    again = action("approve", "Build again", "b", primary=True)
    if not state.get("plan_id"):
        again.update(enabled=False, primary=False, reason="there is no plan yet")
    elif phase == "revising":
        again.update(enabled=False, primary=False, reason="the plan was being changed; ask for the change again")
    return [again, discard]


def card(info, opener):
    """A short inline note to the user about one run: current phase and how to inspect it.

    `opener` is how this host opens the inline board, such as `/swarm-bridge:board`.
    Hooks show it to the user only."""
    title = " ".join(str(info["title"]).split())[:100]
    head = f"**Swarm: {info['label']}**: {title}"
    topic = info.get("topic", "")
    inspect = f"{opener} {topic}".strip() if topic else opener
    if info["is_running"]:
        return f"{head}\n\nNow: {info['step']}. Inspect: `{inspect}`."
    acts = ", ".join(a["label"].lower() for a in info["actions"] if a["enabled"])
    return f"{head}\n\nInspect: `{inspect}` ({acts})." if acts else f"{head}\n\nInspect: `{inspect}`."


def describe(state):
    """What the plugins show. Adds what only this moment can say: is it running, and who is busy."""
    running = is_running(state)
    label = LABELS[state["phase"]] if running or state["phase"] not in ACTIVE else "interrupted"
    roster = {}
    with contextlib.suppress(comm.CommError, OSError):
        tdir = comm._topic_dir(state["root"], state["topic"])
        roster = {r["name"]: r["state"] for r in comm.status(tdir, state["topic"])["roster"]}
    keys = ("topic", "title", "phase", "step", "started", "updated", "check", "plan", "plan_id", "objections",
            "worktree", "patch", "review", "check_exit", "check_before", "attempts", "files", "error", "host",
            "questions", "dirty_base", "repos")
    info = {k: state.get(k) for k in keys}
    # Names of files and folders come from the repository and end up on every screen.
    info.update({k: comm._printable(info[k]) for k in ("title", "step", "check") if info[k]})
    info["files"] = info["files"] and [comm._printable(f) for f in info["files"]]
    end = time.time() if running else state["updated"]
    # Until the user has chosen, the team in the record is only a stand-in.
    team = [] if state.get("choosing") else state["team"]
    team = [{**m, "state": roster.get(m["name"], "waiting") if running else "waiting"} for m in team]
    info.update(label=label, is_running=running, seconds=int(end - state["started"]), team=team,
                actions=actions(state, running), requirements=state.get("requirements", []), brief=None,
                choosing=state.get("choosing") or [], split=state.get("split") or [])
    with contextlib.suppress(comm.CommError, OSError):
        info["brief"] = state.get("problem") or (
            comm._topic_dir(state["root"], state["topic"]) / BRIEF).read_text(encoding="utf-8").rstrip()
    if state["phase"] == "asking":
        info["summary"] = flow.ask_text(state)
    if state["phase"] in ("done", "applied"):
        info["ready"] = (
            state.get("review") == "PASS"
            and state.get("check_exit") in (0, None)
            and not state.get("outside_scope")
        )
        if state["phase"] == "done" and Path(state["worktree"]).is_dir():
            info["summary"] = load(state["topic"]).summary()
    return info


# --- commands ------------------------------------------------------------------------------------

def slug(problem):
    words = re.findall(r"[a-z0-9]+", problem.lower())
    skip = ("the", "a", "an", "is", "in", "of", "to", "and", "it", "for")
    words = [w for w in words if w not in skip][:3] or ["task"]
    return f"{'-'.join(words)[:24].strip('-')}-{datetime.now():%m%d-%H%M%S}"


def _resolve_repos(where, repo_args):
    """Resolve one or more repo paths into deduplicated repo root Paths."""
    raw = [Path(r).expanduser() for r in (repo_args or [where])]
    tops, seen = [], set()
    for p in raw:
        if not p.is_dir():
            raise comm.CommError(f"Directory does not exist: {p}")
        top = env.repo_top(p)
        if top is None:
            raise comm.CommError(f"{p} is not in a git repository. Solve builds in a git worktree, so it needs one.")
        if top not in seen:
            seen.add(top)
            tops.append(top)
    return tops


def cmd_solve(args):
    problem = sys.stdin.read() if args.problem == ["-"] else " ".join(args.problem)
    if not problem.strip():
        raise comm.CommError('What would you like to solve? Example: solve "the login page logs people out"')
    where = Path(args.cwd).expanduser()
    if not where.is_dir():
        raise comm.CommError(f"Directory does not exist: {where}")
    tops = _resolve_repos(where, getattr(args, "repo", None))
    run = start(problem.strip(), tops[0], env.board_root(where), args, extra_tops=tops[1:])
    return go(run, args)


def _create_worktree(top, worktree, topic, base):
    if Path(worktree).exists():
        raise comm.CommError(f"Worktree path '{worktree}' already exists; choose another --topic.")
    env.git(top, "worktree", "add", "-q", "-b", f"solve/{topic}", str(worktree), base)
    try:
        env.link_dependencies(top, worktree)
    except BaseException:
        with contextlib.suppress(comm.CommError, OSError):
            if Path(worktree).is_dir():
                env.git(top, "worktree", "remove", "--force", str(worktree))
            env.git(top, "branch", "-q", "-D", f"solve/{topic}")
        raise


def ensure_worktree(run):
    changed = False
    for entry in run.repos:
        if entry.get("worktree_made", True) and Path(entry["worktree"]).is_dir():
            continue
        _create_worktree(Path(entry["repo"]), Path(entry["worktree"]), run.topic, entry["base"])
        entry["worktree_made"] = True
        changed = True
    if changed:
        extra = {"repos": run.repos} if run.multi else {}
        run.save(worktree_made=True, **extra)


def start(problem, top, root, args, extra_tops=()):
    all_tops = [top, *extra_tops]
    multi = len(all_tops) > 1
    bases = {}
    for repo in all_tops:
        try:
            bases[repo] = env.git(repo, "rev-parse", "HEAD").strip()
        except comm.CommError:
            raise comm.CommError(
                f"{repo} has no commit yet. Make one first, so there is something to build on."
            ) from None
    base = bases[top]
    if args.notify:
        comm._name(args.notify, "notify")
    # Ask only when interactive and no team is saved (or in demo). A saved regular team starts immediately.
    demo = args.func is cmd_demo
    person = args.ask or args.host in ("claude", "pi", "agy") or (sys.stdin.isatty() and sys.stdout.isatty())
    saved = None if demo else env.saved_team()
    asks = person and not args.team and (demo or not saved)
    ask, teams = look_around(args.host, demo, saved=saved) if asks else ([], [])
    team = env.parse_team(env.auto_team(args.host)) if asks else env.choose_team(args.team, args.host)
    backend = agents.backend("omnigent" if args.omnigent else "cli")
    if not asks:
        backend.check(team)
    topic = args.topic or slug(problem)
    path, tdir = _path(topic), comm._topic_dir(root, topic)
    worktrees = {repo: repo.parent / f"{repo.name}-{topic}" for repo in all_tops}
    worktree = worktrees[top]
    if path.exists() or any(wt.exists() for wt in worktrees.values()) or (tdir.is_dir() and comm.messages(tdir)):
        raise comm.CommError(f"'{topic}' already exists; choose another --topic.")
    checks = {repo: (None if args.no_check else (args.check if (args.check and not multi) else env.find_check(repo)))
              for repo in all_tops}
    check = checks[top]
    dirties = {repo: bool(flow.changed_files(repo, "HEAD")) for repo in all_tops}
    dirty = any(dirties.values())
    if dirty:
        print("Note: your uncommitted changes are not part of this; agents start from your last commit.",
              file=sys.stderr)
    made = []
    worktree_made = False
    if not ask:
        try:
            for repo in all_tops:
                _create_worktree(repo, worktrees[repo], topic, bases[repo])
                made.append((repo, worktrees[repo]))
        except BaseException:
            for repo, wt in reversed(made):
                with contextlib.suppress(comm.CommError, OSError):
                    if wt.is_dir():
                        env.git(repo, "worktree", "remove", "--force", str(wt))
                    env.git(repo, "branch", "-q", "-D", f"solve/{topic}")
            raise
        worktree_made = True
        comm.lead(tdir, "claim", team[0]["name"])
    title = comm._printable(next(line for line in problem.splitlines() if line.strip()).strip(), 80)
    now = time.time()
    state = {
        "topic": topic, "title": title, "root": str(root), "repo": str(top), "worktree": str(worktree), "base": base,
        "worktree_made": worktree_made, "dirty_base": dirty,
        "team": team, "backend": "omnigent" if args.omnigent else "cli", "check": check, "host": args.host,
        "notify": args.notify, "phase": "discussing", "step": "starting", "started": now, "updated": now,
        "problem": problem.rstrip(), "sessions": {}, "objections": {}, "noise": [], "turns": [],
        "demo": demo,
    }
    if multi:
        state["repos"] = [{
            "name": repo.name, "repo": str(repo), "worktree": str(worktrees[repo]), "base": bases[repo],
            "worktree_made": worktree_made, "dirty_base": dirties[repo], "check": checks[repo],
            "patch": None, "fingerprint": None, "files": [], "noise": [],
        } for repo in all_tops]
    run = flow.Flow(state, path, backend)
    if ask:
        run.s.update(phase="asking", step="waiting for you", choosing=teams, questions=ask)
    run.save()
    repo_lines = (
        "\n\nREPOS\n" + "\n".join(f"- {r['name']}: {r['worktree']} (check: {r['check'] or 'none'})"
                                  for r in state["repos"])
        if multi else ""
    )
    run.post("swarm", "brief", f"PROBLEM\n{problem}{repo_lines}\n\nCHECK: {check or 'none'}")
    comm._atomic_write(comm._topic_dir(root, topic) / BRIEF, problem + "\n")
    if not args.background:
        who = "" if ask else f"Team:  {env.describe(team)}\n"
        print(f"{title}\nTopic: {topic}\n{who}Check: {check or 'none'}\n", flush=True)
    return run


def look_around(host, demo=False, saved=None):
    """What the user can choose from. A slow agent is shown without its list, so the question never waits long."""
    kinds = env.installed()
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(kinds))) as pool:
        found = pool.map(lambda k: agents.capabilities(k, 10)["models"], kinds)
        return env.who_is_here(host, dict(zip(kinds, found, strict=True)), demo, saved=saved)


def read_team(text, teams):
    """What a person typed, as one of the offered teams, a saved preset, a team of their own, or 'none'."""
    said = " ".join(text.split()).strip(" .!\"'`")
    pick = re.sub(r"^(use |option |number |#)+(?=\d+$)", "", said.lower())
    if pick.isdecimal() and 1 <= int(pick) <= len(teams):
        return teams[int(pick) - 1]
    if pick in env.NOBODY:
        return "none"
    presets = env.saved_presets()
    if pick in presets:
        return presets[pick]
    pick = re.sub(r"^(only|just|use) | (only|alone|for everything)$", "", said, flags=re.I)
    pick = re.sub(r"\s*(?:,|\+|&|\band\b|\bthen\b)\s*", ",", pick, flags=re.I)
    if "," not in pick:
        kind, _, model = (s.strip() for s in pick.partition(":"))
        if kind.lower() in env.KINDS:  # one agent in every role
            return ",".join([f"{kind.lower()}:{model}"] * 3) if model else env.everywhere(kind.lower())
    try:
        env.parse_team(pick)
        return pick
    except comm.CommError:
        word = next((w for w in re.findall(r"\w+", said.lower()) if w in agents.CLAUDE_MODELS), None)
        hint = f' "{word}" is a model: write claude:{word}.' if word and f":{word}" not in said.lower() else ""
        raise comm.CommError(
            f"Did not understand \"{comm._printable(said, 60)}\". Nobody has started. "
            f"Answer 1 to {len(teams)}, {'none, ' if 'none' in teams else ''}a preset name, or a team as "
            f"lead,builder,reviewer, such as {env.TEAM_EXAMPLE}.{hint} Agents: {', '.join(env.installed())}."
        ) from None


def refuse_unknown_models(team):
    members = list({(m["kind"], m["model"]): m for m in team}.values())
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(members)) as pool:
        wrong = next(filter(None, pool.map(agents.unknown_model, members)), None)
    if wrong:
        raise comm.CommError(wrong)


def take_team(run, text):
    """The user's pick becomes the run's team. False if they want no team for this problem."""
    pick = read_team(text, run.s["choosing"])
    if pick == "none" and run.s.get("demo"):
        raise comm.CommError(f"The demo is there to show a team, so it needs one. Drop it with: {run.hint('discard')}")
    if pick == "none":
        problem = run.brief()
        cleanup(run)
        run.save(phase="discarded", step="no swarm", team=[], choosing=None, questions=None)
        print(f"No swarm: nobody was started. Give your request to one agent:\n\n{problem}")
        return False
    team = env.parse_team(pick)
    run.backend.check(team)
    refuse_unknown_models(team)
    ensure_worktree(run)
    comm.lead(comm._topic_dir(run.s["root"], run.topic), "claim", team[0]["name"])
    # Save teams only when the user explicitly runs `team`; never silently lock a one-off pick.
    run.save(team=team, choosing=None, questions=None, phase="discussing", step="starting")
    return True


def go(run, args):
    """Do the next phase here, or leave it to a background process and return at once."""
    topic = run.topic
    if run.s["phase"] == "asking":  # only a new run: who works on it is still open
        if args.background:
            print(f"topic={topic}")
            return 0
        print(f"{run.questions_text()}\n")
        text = input("Your answer (empty to answer later): ") if sys.stdin.isatty() and sys.stdout.isatty() else ""
        if not text.strip():
            print(f"Answer: {run.hint('answer')} <team>")
            return 0
        if not take_team(run, text):
            return 0
    if not args.background:
        return advance(topic, ask=sys.stdin.isatty() and sys.stdout.isatty())
    run.save()  # restarts the grace period in which the new process must take the lock
    fd = os.open(_path(topic).with_suffix(".log"), os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "ab") as log:
        subprocess.Popen([sys.executable, "-B", __file__, "_run", topic], stdin=subprocess.DEVNULL,
                         stdout=log, stderr=log, start_new_session=True)
    print(f"topic={topic}")
    return 0


@contextlib.contextmanager
def working_on(topic):
    """The lock keeps two builds out of one worktree and tells others which process to stop."""
    lock = open(_path(topic).with_suffix(".lock"), "a+", encoding="utf-8")  # noqa: SIM115
    with lock:
        for attempt in range(10):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                # A status check holds the lock for an instant; only a real run keeps it.
                if attempt == 9:
                    raise comm.CommError(f"'{topic}' is already running.") from None
                time.sleep(0.05)
        lock.truncate(0)
        lock.write(str(os.getpid()))
        lock.flush()

        def stop(*_):
            agents.stop_all()
            raise Cancelled("cancelled")

        old = signal.signal(signal.SIGTERM, stop)
        try:
            yield
        finally:
            signal.signal(signal.SIGTERM, old)


def advance(topic, ask=False):
    with working_on(topic):
        run = load(topic, out=lambda text: print(text, flush=True))
        try:
            if run.s["phase"] in ("discussing", "revising"):
                run.discuss() if run.s["phase"] == "discussing" else run.revise()
                if run.s["phase"] == "asking":
                    print(f"\n{run.questions_text()}\n")
                    text = input("Your answer (empty to answer later): ").strip() if ask else ""
                    if not text:
                        print(f"Answer them: {run.hint('answer')} <your answer>")
                        return 0
                    run.post(flow.USER, "reply", text)
                    run.save(phase="discussing")
                    run.discuss()
                print(f"\n{run.plan_text()}\n")
                if not ask or input("Build this plan? [y/N] ").strip().lower() != "y":
                    print(f"Nothing is built yet.\nBuild it:  {run.hint('approve')}\n"
                          f"Change it: {run.hint('change')} <what to change>")
                    return 0
                run.save(phase="building", step="starting")
            if run.s["phase"] != "building":
                raise comm.CommError(f"'{topic}' is {LABELS[run.s['phase']]}; there is nothing to do.")
            run.build()
        except (comm.CommError, OSError, KeyboardInterrupt) as exc:
            # An agent turn that dies because of a cancel reports its own error first; the cancel is the reason.
            was_cancelled = isinstance(exc, (Cancelled, KeyboardInterrupt)) or agents._stopping
            reason = "cancelled by the user" if was_cancelled else str(exc) or type(exc).__name__
            run.save(phase="cancelled" if was_cancelled else "failed", step=reason, error=reason)
            run.post("swarm", "blocker", f"Stopped: {reason}")
            if not was_cancelled:
                run.notify(f"{topic} stopped: {reason}")
            raise comm.CommError(reason) from exc
    print(f"\n{run.summary()}")
    if run.s.get("lesson"):
        print(f"\n{run.lesson_text()}\nKeep it for next time: {run.hint('learn')}")
    return 0 if run.ready or (run.s["review"] == "PASS" and run.s["check_exit"] is None) else 1


def cmd_approve(args):
    run = pick(args, ("planned", "failed", "cancelled"), "waiting for approval")
    if is_running(run.s):
        raise comm.CommError(f"'{run.topic}' is already running.")
    # An interrupted or failed build can be approved again; it continues from the files in the worktree.
    if not run.s.get("plan_id") or run.s["phase"] not in ("planned", "building", "failed", "cancelled"):
        raise comm.CommError(f"'{run.topic}' is {LABELS[run.s['phase']]}; there is no plan waiting for approval.")
    parallel = bool(getattr(args, "parallel", False))
    if parallel and not run.s.get("split"):
        raise comm.CommError(f"'{run.topic}' has no parallel split in its plan; approve without --parallel.")
    run.backend.check(run.team)
    run.save(phase="building", step="starting", error=None, parallel=parallel,
             notify=args.notify or run.s.get("notify"))
    mode = " (parallel split)" if parallel else ""
    run.post("swarm", "reply", f"The user approved plan {run.s['plan_id']}{mode}.")
    return go(run, args)


def cmd_answer(args):
    run, text = _topic_and_text(args, ("asking",), "waiting for an answer")
    if not text and run.s.get("choosing"):
        raise comm.CommError("Say who should work on it: a number, none, preset, or team.")
    if not text:
        raise comm.CommError("Say what they should know. \"You decide\" is an answer too.")
    if run.s["phase"] != "asking":
        raise comm.CommError(f"'{run.topic}' is {LABELS[run.s['phase']]}; nobody is waiting for an answer.")
    if run.s.get("choosing"):
        if not take_team(run, text):
            return 0
        run.save(notify=args.notify or run.s.get("notify"))
        return go(load(run.topic), args)
    run.backend.check(run.team)
    run.post(flow.USER, "reply", text)
    run.save(phase="discussing", step="starting", notify=args.notify or run.s.get("notify"))
    return go(run, args)


def cmd_learn(args):
    """Keep what the retro suggested, or the user's own words. Only what the user keeps reaches the agents."""
    run, text = _topic_and_text(args, ("done", "applied"), "finished")
    lesson = run.s.get("lesson") or {}
    if not text and not lesson:
        raise comm.CommError("No lesson is waiting here. Add your own words, for example: builder: add a test first")
    who, words = (retro.parse(text) or (lesson.get("who", "project"), comm._printable(" ".join(text.split()), 240))
                  ) if text else (lesson["who"], lesson["text"])
    where = retro.keep(who, words, run.s["repo"])
    if lesson and not is_running(run.s):
        run.save(lesson=None)
    print(f"Kept for {retro.WHO[who]}: {words}\nEdit or remove it in {where}")
    return 0


def cmd_retro(args):
    """What the team has learned, and what the last retros suggest."""
    waiting = [s for s in runs(env.board_root(args.cwd)) if s.get("lesson")]
    have = False
    for who, title in (("project", "This project"), ("team", "The team, in every project")):
        where = retro.path(who, args.cwd)
        found = retro.read(where)
        if found:
            have = True
            print(f"{title} ({where})\n" + "\n".join(f"  {w}: {text}" for w, text in found) + "\n")
    for state in waiting:
        print(f"Suggested after {state['topic']}, for {retro.WHO[state['lesson']['who']]}: {state['lesson']['text']}\n"
              f"  keep it: {flow.command_for(args.host or state.get('host'), 'learn', state['topic'])}")
    if not have and not waiting:
        print("No lessons yet. When a build is sent back, by the review or by you, the team holds a blameless "
              "retro and suggests one. You decide whether to keep it.")
    return 0


def cmd_change(args):
    run, text = _topic_and_text(args, ("planned", "done"), "ready to change")
    if not text:
        raise comm.CommError("Say what to change.")
    if is_running(run.s):
        raise comm.CommError(f"'{run.topic}' is working. Use `say` to add a remark; it is read on the next turn.")
    if run.s["phase"] == "planned":
        update = {"phase": "revising", "split": [], "parallel": False}
    elif run.s["phase"] == "done":
        update = {"phase": "building", "request": True, "parallel": False}
    else:
        raise comm.CommError(f"'{run.topic}' is {LABELS[run.s['phase']]}; only a plan or a result can be changed.")
    run.backend.check(run.team)
    run.post(flow.USER, "reply", text)
    # What the user sent back says more about the agents than their own reviews do.
    changes = [*run.s.get("changes", []), "plan" if run.s["phase"] == "planned" else "result"]
    run.save(**update, changes=changes, step="starting", notify=args.notify or run.s.get("notify"))
    return go(run, args)


def cmd_say(args):
    run, text = _topic_and_text(args, ("discussing", "revising", "building", "asking", "planned"),
                                "active", running_ok=True)
    if not text:
        raise comm.CommError("Say something.")
    if run.s["phase"] in ("done", "applied", "discarded", "failed", "cancelled"):
        raise comm.CommError(f"'{run.topic}' is {LABELS[run.s['phase']]}; remarks only reach active or planned runs.")
    print(run.post(flow.USER, "reply", text))
    return 0


def cmd_cancel(args):
    if args.topic:
        topics = [load(args.topic).topic]
    else:
        topics = [s["topic"] for s in runs(env.board_root(args.cwd)) if is_running(s)]
    if len(topics) > 1:
        raise comm.CommError(f"Which one? {', '.join(topics)}")
    pid = _lock_holder(topics[0]) if topics else None
    if not pid:
        waiting = [s["topic"] for s in runs(env.board_root(args.cwd)) if s["phase"] == "asking"
                   and args.topic in (None, s["topic"])]
        if waiting:
            raise comm.CommError(f"Nothing is running. {waiting[0]} waits for your answer. "
                                 f"To drop it: {load(waiting[0]).hint('discard')}")
        raise comm.CommError("Nothing is running here.")
    os.kill(pid, signal.SIGTERM)
    deadline = time.time() + 20
    while time.time() < deadline:
        if _lock_holder(topics[0]) is None:
            print(f"Cancelled {topics[0]}. What was done so far is kept.")
            return 0
        time.sleep(0.1)
    raise comm.CommError(f"{topics[0]} did not stop; its process is {pid}.")


def cmd_diff(args):
    run = pick(args, ("done",), "finished")
    if Path(run.s["worktree"]).is_dir():
        text = run.diff()
    elif run.s.get("patch"):
        text = Path(run.s["patch"]).read_text(encoding="utf-8")
    else:
        raise comm.CommError(f"'{run.topic}' has no changes.")
    # A file can hold sequences that hide lines from whoever decides here; a pipe gets every byte.
    print(flow.text_only(text) if sys.stdout.isatty() else text, end="")
    return 0


def cmd_apply(args):
    run = pick(args, ("done",), "finished")
    if run.s["phase"] != "done" or is_running(run.s):
        raise comm.CommError(f"'{run.topic}' is {LABELS[run.s['phase']]}; only a finished result can be applied.")
    if not run.multi:
        diff = run.diff()
        if run.fingerprint(diff) != run.s["fingerprint"]:
            reviewed, now = by_file(Path(run.s["patch"]).read_text(encoding="utf-8")), by_file(diff)
            changed = sorted(f for f in reviewed.keys() | now.keys() if reviewed.get(f) != now.get(f))
            if not args.anyway:
                raise comm.CommError(
                    f"Files changed after the review: {', '.join(changed)}. Nothing was applied. To have the change "
                    f"checked and reviewed: {run.hint('change')} <what you changed>. To apply it as it is: "
                    f"{run.hint('apply')} --anyway")
            # The user chose to keep their own edits, so the stored patch must be what gets applied.
            comm._atomic_write(Path(run.s["patch"]), diff)
        r = subprocess.run(["git", "apply", "--whitespace=nowarn", run.s["patch"]], cwd=run.s["repo"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise comm.CommError(
                f"It does not fit your current files, so nothing was changed: {comm._printable(r.stderr.strip())}. "
                f"Commit or stash what conflicts, or merge by hand from {run.s['worktree']}")
        run.save(phase="applied", step="applied")
        cleanup(run)
        print(f"Applied to {run.s['repo']}, not committed: {', '.join(run.s['files'])}\n"
              f"Undo: git -C {run.s['repo']} apply -R {run.s['patch']}")
        return 0
    # Multi-repo: validate fingerprints and `git apply --check` across ALL repos before applying ANY.
    to_apply = []
    for entry in run.repos:
        r_diff = run._repo_diff(entry)
        if not r_diff.strip():
            continue
        r_patch = Path(entry["patch"])
        if run.fingerprint(r_diff) != entry.get("fingerprint"):
            reviewed = by_file(r_patch.read_text(encoding="utf-8")) if r_patch.exists() else {}
            now = by_file(r_diff)
            changed = sorted(f for f in reviewed.keys() | now.keys() if reviewed.get(f) != now.get(f))
            if not args.anyway:
                raise comm.CommError(
                    f"[{entry['name']}] Files changed after the review: {', '.join(changed)}. Nothing was applied. "
                    f"To apply as is: {run.hint('apply')} --anyway")
            comm._atomic_write(r_patch, r_diff)
        chk = subprocess.run(["git", "apply", "--check", "--whitespace=nowarn", str(r_patch)],
                             cwd=entry["repo"], capture_output=True, text=True)
        if chk.returncode != 0:
            raise comm.CommError(
                f"[{entry['name']}] Does not fit your current files, so nothing was changed in any repo: "
                f"{comm._printable(chk.stderr.strip())}. Merge by hand from {entry['worktree']}")
        to_apply.append(entry)
    applied_lines = []
    for entry in to_apply:
        r = subprocess.run(["git", "apply", "--whitespace=nowarn", entry["patch"]], cwd=entry["repo"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise comm.CommError(
                f"[{entry['name']}] Failed to apply: {comm._printable(r.stderr.strip())}.")
        applied_lines.append(
            f"Applied to {entry['repo']}, not committed: {', '.join(entry.get('files') or [])}\n"
            f"Undo: git -C {entry['repo']} apply -R {entry['patch']}"
        )
    run.save(phase="applied", step="applied", repos=run.repos)
    cleanup(run)
    print("\n".join(applied_lines) if applied_lines else "No changes to apply.")
    return 0


def by_file(diff):
    """A diff cut into its files, to name the ones that differ between two diffs."""
    parts = re.split(r"^(?=diff --git )", diff, flags=re.M)
    return {m.group(1): part for part in parts if (m := re.match(r"diff --git a/(.+?) b/", part))}


def cleanup(run):
    """Remove every worktree and branch this tool made. Patches, the plan and the board stay."""
    for entry in run.repos:
        if not entry.get("worktree_made", True):
            continue
        if Path(entry["worktree"]).is_dir():
            env.git(entry["repo"], "worktree", "remove", "--force", entry["worktree"])
        with contextlib.suppress(comm.CommError):
            env.git(entry["repo"], "branch", "-q", "-D", f"solve/{run.topic}")


def cmd_discard(args):
    run = pick(args, ("asking", "planned", "done", "failed", "cancelled"), "open to discard")
    if is_running(run.s):
        raise comm.CommError(f"'{run.topic}' is working; cancel it first.")
    if run.s["phase"] in ("applied", "discarded"):
        raise comm.CommError(f"'{run.topic}' is already {run.s['phase']}.")
    cleanup(run)
    run.save(phase="discarded", step="discarded")
    kept = f" Its last patch is kept: {run.s['patch']}" if run.s.get("patch") else ""
    print(f"Discarded {run.topic}.{kept}")
    return 0


def ago(seconds):
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds >= size:
            return f"{int(seconds // size)}{unit}"
    return f"{int(seconds)}s"


def cmd_status(args):
    root = env.board_root(args.cwd)
    if args.topic:
        found = [load(args.topic).s]
    else:
        all_runs = runs(root, args.all)
        # Always surface unfinished runs ahead of applied/discarded history.
        active = [s for s in all_runs if s["phase"] not in ("applied", "discarded")]
        closed = [s for s in all_runs if s["phase"] in ("applied", "discarded")]
        found = (active + closed)[:20]
    if getattr(args, "json", False):
        print(json.dumps({"version": VERSION, "root": str(root), "start": START,
                          "runs": [describe(s) for s in found]}))
        return 0
    if not found:
        print('Nothing here yet. Start with: solve "what is wrong"   or try it safely with: demo')
    for state in found:
        info = describe(state)
        print(f"{info['topic']}  {info['label']}, {ago(info['seconds'])}\n  {info['title']}")
        if info["team"]:
            print(f"  team: {env.describe(info['team'])}")
        if info["is_running"]:
            print(f"  now: {info['step']}")
        elif info["error"] and info["phase"] in ("failed", "cancelled"):
            print(f"  why: {info['error']}")
        host = args.host or state.get("host")
        for a in info["actions"]:
            if a["enabled"]:
                more = {"say": " <what to say>", "change": " <what to change>",
                        "answer": " <your answer>"}.get(a["id"], "")
                cmd_id = "approve" if a["id"] == "approve-parallel" else a["id"]
                extra = " --parallel" if a["id"] == "approve-parallel" else ""
                print(f"  {a['label'].lower():<18} {flow.command_for(host, cmd_id, info['topic'])}{extra}{more}")
    if args.topic:
        run = load(args.topic)
        if run.s["phase"] == "done":
            print(f"\n{run.summary()}")
        elif run.s.get("plan") and run.s["phase"] == "planned":
            print(f"\n{run.plan_text()}")
    return 0


def cmd_show(args):
    """The plan or the result, whichever is newest."""
    run = pick(args, None, "available to show", running_ok=True)
    if run.s["phase"] == "asking":
        print(f"{run.questions_text()}\n\nAnswer them: {run.hint('answer')} <your answer>")
    elif run.s["phase"] == "done":
        print(run.summary())
        if run.s.get("lesson"):
            print(f"\n{run.lesson_text()}\nKeep it for next time: {run.hint('learn')}")
    elif run.s.get("plan"):
        print(run.plan_text())
    else:
        print(f"{run.s['title']}\n{describe(run.s)['label']}: {run.s['step']}")
    return 0


def cmd_wait(args):
    """Return when the user is needed: the plan or the result is ready, or it stopped."""
    deadline = time.time() + args.timeout if args.timeout else None
    while True:
        state = load(args.topic).s
        if not is_running(state):
            return cmd_show(args) if state["phase"] not in ("failed", "cancelled") else cmd_status(args) or 1
        if deadline and time.time() > deadline:
            print(f"Still {LABELS[state['phase']]}: {state['step']}")
            return 2
        time.sleep(1)


def topics(root):
    """Every topic on the board, newest first: solves and plain threads between agents alike."""
    root = Path(root)
    if not root.is_dir():
        return []
    mine = {s["topic"] for s in runs(root)}
    key = comm.board_key(root)
    found = []
    for tdir in (d for d in root.iterdir() if d.is_dir() and comm._match(comm.TOPIC_RE, d.name)):
        posts = comm.messages(tdir)
        summary = comm.status(tdir, tdir.name)
        found.append({"topic": tdir.name, "is_run": tdir.name in mine, "posts": len(posts),
                      "untrusted": sum(not comm.trusted(key, m) for m in posts),
                      "last": posts[-1]["ts"] if posts else None,
                      "lead": (summary.get("lead") or {}).get("name"), "roster": summary["roster"]})
    return sorted(found, key=lambda t: t["last"] or "", reverse=True)


def cmd_board(args):
    root = env.board_root(args.cwd)
    if not args.topic:
        found = topics(root)
        if args.json:
            print(json.dumps(found))
        else:
            print("\n".join(t["topic"] for t in found) or f"No topics yet in {root}")
        return 0
    key = comm.board_key(root)
    tdir = comm._topic_dir(root, args.topic)
    posts = [m for m in comm.messages(tdir) if comm.trusted(key, m)]
    if args.json:
        print(json.dumps(posts))
        return 0
    for m in posts:
        print(f"\n[{m['id']}] {m['ts'][11:16]} {m['from']} to {', '.join(m['to'])}, {m['type']}")
        print("\n".join(f"  {line}" for line in flow.text_only(m["body"]).rstrip().splitlines()))
    if not posts:
        print(f"No posts on '{args.topic}' in {root}")
    return 0


def _print_presets():
    presets = env.saved_presets()
    if presets:
        print("Saved presets:")
        for name, spec_text in sorted(presets.items()):
            print(f"  {name:<16} {spec_text}")


def cmd_team(args):
    parts = [p for p in (args.team or []) if p]
    if parts:
        sub = parts[0].lower()
        if sub in ("auto", "clear"):
            env.save_team(None)
        elif sub == "list":
            saved = env.saved_team()
            print(f"Regular team: {env.describe(env.parse_team(saved))}" if saved else "Regular team: none")
            _print_presets()
            return 0
        elif sub == "save":
            if len(parts) < 3:
                raise comm.CommError("Usage: team save <name> <lead,builder[,reviewer]>")
            name, spec_text = parts[1], " ".join(parts[2:])
            refuse_unknown_models(env.parse_team(spec_text))
            key = env.save_preset(name, spec_text)
            print(f"Saved preset '{key}': {env.describe(env.parse_team(spec_text))}")
            return 0
        elif sub == "use":
            if len(parts) != 2:
                raise comm.CommError("Usage: team use <preset>")
            presets = env.saved_presets()
            key = parts[1].lower()
            if key not in presets:
                raise comm.CommError(f"No saved preset named '{comm._printable(parts[1])}'.")
            refuse_unknown_models(env.parse_team(presets[key]))
            env.save_team(presets[key])
        elif sub in ("delete", "remove"):
            if len(parts) != 2:
                raise comm.CommError("Usage: team delete <preset>")
            key = env.delete_preset(parts[1])
            print(f"Deleted preset '{key}'.")
            return 0
        else:
            spec_text = env.resolve_team_spec(" ".join(parts))
            refuse_unknown_models(env.choose_team(spec_text))  # do not save what would not work
            env.save_team(spec_text)
    if not env.saved_team():
        print("\n".join(["Team: not saved; every solve offers single-agent and team choices.",
                         *look_around(args.host)[0],
                         "To save a regular team: `team <lead,builder,reviewer>` or `team save <name> <spec>`."]))
        _print_presets()
        return 0
    team = env.choose_team(host=args.host)
    print(
        f"Team: {env.describe(team)}\n"
        "Saved as regular team. `team auto` forgets it; `team save <name> <spec>` saves presets."
    )
    _print_presets()
    if env.same_model(team):
        print(f"Note: {env.same_model(team)}")
    return 0


def cmd_stats(args):
    root = env.board_root(args.cwd)
    states, text = record.report(runs(root, everywhere=not args.here), args.demos)
    if args.json:
        print(json.dumps({"schema_version": 1, "runs": [record.pack(s) for s in states]}))
    else:
        print(text)
    return 0


def cmd_capabilities(args):
    kinds = [args.agent] if args.agent else env.installed()
    if args.agent and not shutil.which(args.agent):
        raise comm.CommError(f"{args.agent} is not on PATH.")
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(kinds))) as pool:
        found = dict(zip(kinds, pool.map(agents.capabilities, kinds), strict=True))
    if args.json:
        print(json.dumps({"schema_version": 1, "agents": found}))
        return 0
    for kind, info in found.items():
        more = " (a full model name works too)" if info["source"] == "default" else ""
        note = f": no list ({info['error']})" if info["error"] else f", {len(info['models'])} models{more}"
        print(f"{kind}{note}")
        # As a team takes them, so a line can be copied.
        print("".join(f"  {kind}:{m}\n" for m in info["models"]), end="")
    print("\nUse them in a team of lead,builder,reviewer: solve --team or team" if found else "No agent is on PATH.")
    return 0


def try_team(text, host):
    """Each agent of the team does what a solve will ask of it: the builder edits a file, the others answer."""
    try:
        team = env.choose_team(text, host)
    except comm.CommError:
        return []  # doctor has said why
    # The same agent and model in two reading roles is one question, not two.
    jobs = {(m["kind"], m["model"], i == 1): m for i, m in enumerate(team) if shutil.which(m["kind"])}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(jobs))) as pool:
        wrong = list(pool.map(agents.try_out, jobs.values(), [write for _, _, write in jobs]))
    return [{"level": "fail" if problem else "ok", "name": f"{kind} {'edits' if write else 'answers'}",
             "text": problem or f"yes{f' [{model}]' if model else ''}"}
            for (kind, model, write), problem in zip(jobs, wrong, strict=True)]


def cmd_doctor(args):
    found = env.doctor(args.cwd, args.host, args.team)
    if args.live:
        found += try_team(args.team, args.host)
    if args.json:
        print(json.dumps(found))
    else:
        for c in found:
            print(f"{c['level']:<5}{c['name']:<15}{c['text']}")
        if not any(c["level"] == "fail" for c in found):
            print("\nAll set." + ("" if args.live else " To try each agent of the team for real: doctor --live"))
    return 1 if any(c["level"] == "fail" for c in found) else 0


def cmd_demo(args):
    """A real run on a throwaway project, so the first try risks nothing."""
    folder = Path(tempfile.mkdtemp(prefix="swarm-demo-")) / "demo-shop"
    for name, text in DEMO.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    ident = ("-c", "user.name=swarm demo", "-c", "user.email=demo@example.invalid", "-c", "commit.gpgsign=false")
    env.git(folder, "init", "-q")
    env.git(folder, "add", ".")
    env.git(folder, *ident, "commit", "-qm", "Demo shop")
    if not args.background:
        print(f"Made a small project with a bug in {folder}\n")
    args.check, args.no_check = "python3 -m unittest discover -s tests", False
    # The board stays the one of the user's own folder, so the run shows up where they are looking.
    return go(start(DEMO_PROBLEM, folder, env.board_root(args.cwd), args), args)


def cmd_sign(_args):
    print(f"Made a signing key: {comm.keygen()}\nFrom now on posts without a valid signature are ignored on every "
          "board of this machine, including older unsigned ones.")
    return 0


def parser():
    ap = argparse.ArgumentParser(prog="swarm.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="command")

    def add(name, func, text, topic=None):
        p = sub.add_parser(name, help=text, description=text)
        p.set_defaults(func=func)
        p.add_argument("--cwd", default=".", help="folder to work in (default: this one)")
        p.add_argument("--host", choices=HOSTS, help=argparse.SUPPRESS)
        # For a screen that starts a run for a person, but has no terminal of its own to be recognised by.
        p.add_argument("--ask", action="store_true", help=argparse.SUPPRESS)
        if topic:
            p.add_argument("topic", nargs="?" if topic == "maybe" else None)
        return p

    def runs_agents(p):
        p.add_argument("--background", action="store_true", help="return at once; follow it with status or wait")
        p.add_argument("--notify", metavar="NAME", help="board name to tell when you are needed")
        return p

    def starts(p):
        p.add_argument("--team", help="lead,builder,reviewer as agent[:model], for example claude:haiku,pi,agy")
        p.add_argument("--topic", help="name for this run (default: from the problem)")
        p.add_argument("--omnigent", action="store_true", help="run agents as sessions on a local Omnigent server")
        return runs_agents(p)

    p = starts(add("solve", cmd_solve, "discuss a problem and come back with a plan"))
    p.add_argument("problem", nargs="*", help="what to solve; '-' reads it from stdin")
    p.add_argument("--repo", action="append", metavar="PATH",
                   help="additional or target repository path (repeatable; each gets its own <repo>-<topic> worktree)")
    p.add_argument("--check", help="command that must pass (default: the project's own tests)")
    p.add_argument("--no-check", action="store_true", help="do not run any test command")
    starts(add("demo", cmd_demo, "see a whole run on a throwaway project"))
    p = runs_agents(add("approve", cmd_approve, "build the plan", "maybe"))
    p.add_argument("--parallel", action="store_true", help="build approved SPLIT workstreams in parallel")
    p = runs_agents(add("change", cmd_change, "say what to change in a plan or a result", "maybe"))
    p.add_argument("text", nargs="*", help="'-' reads it from stdin")
    p = runs_agents(add("answer", cmd_answer, "say who should work on it, or answer what the agents asked", "maybe"))
    p.add_argument("text", nargs="*", help="'-' reads it from stdin")
    add("retro", cmd_retro, "what the team has learned, and the lessons it suggests")
    p = add("learn", cmd_learn, "keep a lesson from a retro, or your own words", "maybe")
    p.add_argument("text", nargs="*", help="other words, optionally with who they are for, as in `reviewer: ...`")
    p = add("say", cmd_say, "add a remark while agents work; they read it on their next turn", "maybe")
    p.add_argument("text", nargs="*", help="'-' reads it from stdin")
    add("diff", cmd_diff, "show the result as a diff", "maybe")
    p = add("apply", cmd_apply, "put the result in your checkout, uncommitted", "maybe")
    p.add_argument("--anyway", action="store_true", help="apply even though files changed after the review")
    add("discard", cmd_discard, "drop a run with its worktree and branch", "maybe")
    add("cancel", cmd_cancel, "stop a running solve", "maybe")
    p = add("status", cmd_status, "what is going on here", "maybe")
    p.add_argument("--all", action="store_true", help="every repository")
    p.add_argument("--json", action="store_true")
    add("show", cmd_show, "show the plan or the result again", "maybe")
    p = add("wait", cmd_wait, "wait until you are needed, then show why", "one")
    p.add_argument("--timeout", type=float, default=0, help="seconds (default: no limit); exits 2 when it runs out")
    p = add("board", cmd_board, "read what the agents wrote", "maybe")
    p.add_argument("--json", action="store_true")
    p = add("team", cmd_team, "show or set who leads, builds and reviews, or manage saved presets")
    p.add_argument(
        "team",
        nargs="*",
        help="spec, preset, or: list | save <name> <spec> | use <name> | delete <name> | auto",
    )
    p = add("capabilities", cmd_capabilities, "list the models each installed agent offers")
    p.add_argument("agent", nargs="?", choices=env.KINDS, help="only this one")
    p.add_argument("--json", action="store_true")
    p = add("stats", cmd_stats, "how each agent has done so far, from the runs on this machine")
    p.add_argument("--here", action="store_true", help="only this repository")
    p.add_argument("--demos", action="store_true", help="count demo runs too")
    p.add_argument("--json", action="store_true", help="every turn and review, without problems, plans or code")
    p = add("doctor", cmd_doctor, "check that everything is in place")
    p.add_argument("--team", help="check this team instead of the saved one")
    p.add_argument("--live", action="store_true",
                   help="also give each agent of the team one tiny turn; the builder edits a file")
    p.add_argument("--json", action="store_true")
    add("sign", cmd_sign, "make a key so that only this machine can post on your boards")
    internal = sub.add_parser("_run")  # no help text, so it stays out of --help
    internal.set_defaults(func=lambda a: advance(a.topic))
    internal.add_argument("topic")
    return ap


def main(argv=None):
    ap = parser()
    args, rest = ap.parse_known_args(argv)
    # Older Pythons give up on free text that follows an option, as in `change t1 --background -`.
    words = next((name for name in ("problem", "text") if isinstance(getattr(args, name, None), list)), None)
    if rest and (words is None or any(r.startswith("-") and r != "-" for r in rest)):
        ap.error("unrecognized arguments: " + " ".join(rest))
    if rest:
        getattr(args, words).extend(rest)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("\nswarm: stopped", file=sys.stderr)
        return 130
    except (comm.CommError, OSError) as exc:
        print(f"swarm: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
