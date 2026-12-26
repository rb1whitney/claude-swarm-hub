"""A live view of the solves in one repository, for a terminal next to any agent: the screen pi draws, for everyone.

It reads only what `swarm.py status --json`, `board --json` and `diff` print, and acts only through swarm.py, with
the actions the run offers at that moment. Drawing and keys are plain functions over a View, so they are tested
without a terminal; curses only copies the lines to the screen.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
POLL_S = 2.0
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
TABS = ("overview", "talk", "diff")
TAB_NAMES = {"overview": "Overview", "talk": "Discussion", "diff": "Diff"}
FINISHED = ("applied", "discarded")
# How each action reaches swarm.py. Words go over stdin, never on a command line.
ARGS = {
    "demo": ["demo", "--background", "--ask"], "solve": ["solve", "--background", "--ask", "-"],
    "approve": ["approve", "--background", "{topic}"],
    "approve-parallel": ["approve", "--parallel", "--background", "{topic}"],
    "change": ["change", "{topic}", "--background", "-"],
    "say": ["say", "{topic}", "-"], "apply": ["apply", "{topic}"], "discard": ["discard", "{topic}"],
    "cancel": ["cancel", "{topic}"], "answer": ["answer", "{topic}", "--background", "-"],
    "learn": ["learn", "{topic}"],
}


def clean(text):
    """Agent text, safe to draw: line breaks stay, escape sequences go."""
    return CONTROL_RE.sub("", str(text or "").replace("\t", "    "))


def since(seconds):
    if seconds < 60:
        return f"{seconds}s"
    return f"{seconds // 60}m" if seconds < 3600 else f"{seconds // 3600}h"


class Source:
    """The real thing: swarm.py in a child process, as every plugin uses it."""

    def __init__(self, cwd, host=None):
        self.cwd = str(cwd)
        self.host = ["--host", host] if host else []  # the agent this view is open beside leads what starts here

    def _run(self, args, stdin=""):
        r = subprocess.run([sys.executable, "-B", str(HERE / "swarm.py"), *args, "--cwd", self.cwd],
                           input=stdin, capture_output=True, text=True, timeout=120)
        err = (r.stderr.strip().splitlines() or ["it stopped without saying why"])[-1].removeprefix("swarm: ")
        return r.returncode == 0, r.stdout, err

    def status(self):
        ok, out, err = self._run(["status", "--json"])
        if not ok:
            raise RuntimeError(err)
        return json.loads(out)

    def posts(self, topic):
        ok, out, _ = self._run(["board", topic, "--json"])
        return json.loads(out) if ok else []

    def diff(self, topic):
        ok, out, err = self._run(["diff", topic])
        return out if ok else err

    def act(self, id_, topic, text):
        args = [a.replace("{topic}", topic or "") for a in ARGS[id_]]
        if id_ in ("demo", "solve"):
            args[1:1] = self.host
        ok, out, err = self._run(args, text)
        return ok, (out.strip() or "Done.") if ok else err

    def notify(self, title, body):
        notify(title, body)


def notify(title, body):
    """A desktop notice that the user is needed, where the system has one. Never waits on it."""
    tool = shutil.which("notify-send") or shutil.which("terminal-notifier")
    if not tool:
        return
    argv = [tool, title, body] if tool.endswith("notify-send") else [tool, "-title", title, "-message", body]
    subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


class View:
    def __init__(self, source):
        self.source = source
        self.runs, self.start, self.root = [], [], ""
        self.focus = ""
        self.tab = "overview"
        self.scroll = 0
        self.message = ""
        self.asking = None  # the action that waits for the user's words
        self.typed = ""
        self.extra = ""  # the discussion or diff of the run in focus
        self.problem = ""
        self.done = False
        self._seen = None

    # --- data ---

    def refresh(self):
        try:
            status = self.source.status()
        except Exception as exc:  # a broken setup is shown, not thrown at the terminal
            self.problem = f"Cannot read the board: {exc}"
            return
        self.problem = ""
        self.root, self.start = status.get("root", ""), status.get("start", [])
        self.runs = [r for r in status.get("runs", []) if r["phase"] not in FINISHED]
        working = {r["topic"] for r in self.runs if r["is_running"]}
        if self._seen is not None:
            for r in self.runs:
                if r["topic"] in self._seen and not r["is_running"]:
                    self.source.notify(f"Swarm: {r['label']}", clean(r["title"])[:120])
                    # Never swap the run under the user's fingers: a key meant for one must not reach another.
                    if not any(o["topic"] == self.focus for o in self.runs):
                        self.focus = r["topic"]
        self._seen = working
        if not any(r["topic"] == self.focus for r in self.runs):
            self.focus = self.runs[0]["topic"] if self.runs else ""
        self._load()

    def _load(self):
        run = self.current()
        if run and self.tab == "talk":
            posts = self.source.posts(run["topic"])
            self.extra = "\n\n".join(f"{p['from']}  {p['ts'][11:16]}  {p['type']}\n{clean(p['body']).strip()}"
                                     for p in posts[-60:])
        elif run and self.tab == "diff":
            self.extra = clean(self.source.diff(run["topic"]))
        else:
            self.extra = ""

    def current(self):
        return next((r for r in self.runs if r["topic"] == self.focus), None)

    def offered(self):
        run = self.current()
        return run["actions"] if run else self.start

    def tabs(self):
        run = self.current()
        if not run:
            return ["overview"]
        return list(TABS) if any(a["id"] == "diff" for a in run["actions"]) else ["overview", "talk"]

    # --- keys ---

    def key(self, k):
        if self.asking:
            return self._typing(k)
        if k in ("q", "\x1b"):
            self.done = True
        elif k == "\t" or k == "KEY_RIGHT":
            self._go(1)
        elif k in ("KEY_BTAB", "KEY_LEFT"):
            self._go(-1)
        elif k in ("KEY_DOWN", "j"):
            self.scroll += 1
        elif k in ("KEY_UP", "k"):
            self.scroll = max(0, self.scroll - 1)
        elif k in ("KEY_NPAGE", " "):
            self.scroll += 10
        elif k == "KEY_PPAGE":
            self.scroll = max(0, self.scroll - 10)
        elif k in "123456789" and len(k) == 1:
            if int(k) <= len(self.runs):
                self.focus, self.tab, self.scroll = self.runs[int(k) - 1]["topic"], "overview", 0
                self._load()
        else:
            self._press(k)

    def _go(self, step):
        tabs = self.tabs()
        self.tab = tabs[(tabs.index(self.tab) + step) % len(tabs)] if self.tab in tabs else "overview"
        self.scroll = 0
        self._load()

    def _press(self, k):
        hit = next((a for a in self.offered() if a["key"] == k), None)
        if not hit:
            return
        if not hit["enabled"]:
            self.message = f"Not now: {hit['reason']}."
            return
        if hit["id"] == "diff":
            self.tab, self.scroll = "diff", 0
            self._load()
            return
        if hit["input"]:
            self.asking, self.typed = hit, ""
            return
        self._send(hit, "")

    def _typing(self, k):
        if k == "\x1b":
            self.asking, self.typed, self.message = None, "", ""
        elif k in ("\n", "\r", "KEY_ENTER"):
            hit, text = self.asking, self.typed.strip()
            self.asking, self.typed = None, ""
            if text:
                self._send(hit, text)
        elif k in ("KEY_BACKSPACE", "\x7f", "\b"):
            self.typed = self.typed[:-1]
        elif len(k) == 1 and k.isprintable():
            self.typed += k

    def _send(self, action, text):
        topic = None if action["id"] in ("demo", "solve") else self.focus
        ok, said = self.source.act(action["id"], topic, text)
        found = re.search(r"topic=(\S+)", said or "") if ok else None
        if found:
            self.focus = found.group(1)
            said = "Started. It shows here as it goes; you get a notice when it needs you."
        # Several lines, such as where it was applied and how to undo it, read as one.
        self.message = clean(" ".join(said.split("\n"))) if ok else f"Could not: {clean(said)}"
        self.refresh()

    # --- drawing ---

    def _wrap(self, text, width):
        out = []
        for line in clean(text).split("\n"):
            out.extend(textwrap.wrap(line, width, replace_whitespace=False, drop_whitespace=True) or [""])
        return out

    def body(self, run, width):
        if self.problem:
            return self._wrap(self.problem + "\nswarm.py doctor shows what is missing.", width)
        if not run:
            return self._wrap("Several agents, one problem. They agree on a plan, you approve it, one builds and "
                              "another reviews. Your files stay as they are until you apply the result.", width)
        if self.tab in ("talk", "diff"):
            return self._wrap(self.extra or "Nobody has written anything yet.", width)
        lines = ["   ".join(f"{'*' if m['state'] == 'working' else 'o'} {m['name']}" + (f" ({m['model']})" if m["model"]
                                                                                    else "") for m in run["team"])]
        lines.append("")
        if run["is_running"]:
            lines.append(f"Now: {run['step']}")
        elif run["phase"] == "planned":
            lines += self._wrap(run.get("plan") or "", width)
            for name, said in (run.get("objections") or {}).items():
                lines += self._wrap(f"Still objects, {name}: {said}", width)
            lines.append(f"Will be tested with: {run['check']}" if run.get("check") else "No test command was found.")
            lines += self._wrap("\n".join(a["note"] for a in run["actions"] if a["note"]), width)
        elif run.get("summary"):
            kept = [line for line in run["summary"].split("\n") if not re.match(r"- (See|Keep|Change|Drop) it", line)]
            lines += self._wrap("\n".join(kept), width)
        elif run.get("error"):
            lines += self._wrap(run["error"], width)
        if run.get("requirements"):
            lines += ["", "What the request asked for"]
            for q in run["requirements"]:
                lines += self._wrap(f"{'met    ' if q['met'] else 'NOT MET'}  {q['text']}", width)
        if run.get("brief"):
            lines += ["", "The request, word for word"] + self._wrap(run["brief"], width)
        return lines

    def keys(self):
        parts = []
        for a in self.offered():
            label = a["label"].lower()
            parts.append(f"{a['key']} {label}" if a["enabled"] else f"({a['key']} {label}: {a['reason']})")
        if self.current():
            parts.append("tab next page")
        if len(self.runs) > 1:
            parts.append(f"1-{min(9, len(self.runs))} pick run")
        parts.append("q quit")
        return "   ".join(parts)

    def lines(self, width, height):
        width = max(20, width - 1)  # the last column of a terminal cannot always be written
        cut = lambda s: s[:width]  # noqa: E731
        run = self.current()
        head = [cut(f"Swarm  {self.root}")]
        for i, r in enumerate(self.runs[:9], 1):
            mark = ">" if r["topic"] == self.focus else " "
            state = r["step"] if r["is_running"] else r["label"]
            head.append(cut(f"{mark}{i} {clean(r['title'])[:60]}  [{state}, {since(r['seconds'])}]"))
        head.append("-" * width)
        if run:
            head.append(cut(f"{clean(run['title'])}"))
            head.append(cut("   ".join(f"[{TAB_NAMES[t]}]" if t == self.tab else TAB_NAMES[t] for t in self.tabs())))
        # In full: a note can be a lesson that every agent will follow once the user presses the key.
        notes = [line for a in self.offered() if a["enabled"] and a.get("note")
                 for line in self._wrap(f"! {a['note']}", width)]
        foot = notes + self._wrap(self.keys(), width)
        if self.asking:
            foot += [cut(self.asking["input"]), cut(f"> {self.typed}_  (enter sends, esc gives up)")]
        elif self.message:
            foot.append(cut(self.message))
        body = self.body(run, width)
        room = max(1, height - len(head) - len(foot) - 1)
        self.scroll = max(0, min(self.scroll, max(0, len(body) - room)))
        shown = [cut(line) for line in body[self.scroll:self.scroll + room]]
        below = len(body) - self.scroll - len(shown)
        more = cut(f"... {below} more lines (arrows, space, page down)") if below > 0 else ""
        out = head + shown + [more] + foot
        return out[-height:] if len(out) > height else out


def window_command(cmd, environ=os.environ, which=shutil.which):
    """How to show the view beside the agent: a tmux split when inside tmux, else a new terminal window."""
    if environ.get("TMUX") and which("tmux"):
        return ["tmux", "split-window", "-h", "-l", "50%", " ".join(_quote(c) for c in cmd)]
    for name, flag in (("xdg-terminal-exec", None), ("foot", None), ("kitty", None), ("alacritty", "-e"),
                       ("ghostty", "-e"), ("wezterm", "start"), ("gnome-terminal", "--"), ("konsole", "-e"),
                       ("xterm", "-e")):
        if which(name):
            return [name, *([flag] if flag else []), *cmd]
    return None


def _quote(s):
    return s if re.fullmatch(r"[\w./:@%+=-]+", s) else "'" + s.replace("'", "'\\''") + "'"


def run_curses(cwd, host=None):
    import curses  # only the terminal needs it; tests and Windows without curses do not

    def main(screen):
        curses.curs_set(0)
        screen.timeout(200)
        view = View(Source(cwd, host))
        view.refresh()
        last = time.monotonic()
        while not view.done:
            height, width = screen.getmaxyx()
            screen.erase()
            for y, line in enumerate(view.lines(width, height)):
                try:
                    screen.addstr(y, 0, line, curses.A_BOLD if y == 0 else curses.A_NORMAL)
                except curses.error:
                    pass
            screen.refresh()
            try:
                ch = screen.get_wch()
            except curses.error:
                ch = None
            if ch is not None:
                view.key(curses.keyname(ch).decode() if isinstance(ch, int) else ch)
            if time.monotonic() - last >= POLL_S:
                view.refresh()
                last = time.monotonic()

    curses.wrapper(main)
