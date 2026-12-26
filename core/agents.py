"""How one agent takes one turn: a one-shot command by default, or a session on a local Omnigent server."""

import difflib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import comm

TURN_SECONDS = int(os.environ.get("SWARM_TURN_SECONDS", "900"))
TRY_SECONDS = 120
LIST_SECONDS = 30
# What Claude Code always accepts. It has no command that lists models; a full model name works too.
CLAUDE_MODELS = ["sonnet", "opus", "haiku"]
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_MODEL_RE = re.compile(r"[A-Za-z0-9][\w./:@+\[\]-]*")
DEFAULT_URL = "http://127.0.0.1:6767"

_running, _guard = set(), threading.Lock()
_stopping = False


def run(cmd, cwd, timeout, stdin=None, env=None, shell=False):
    """Run in its own process group so a timeout or a cancel also ends whatever the command started."""
    with _guard:
        if _stopping:
            raise comm.CommError("cancelled")
        proc = subprocess.Popen(
            cmd, cwd=cwd, env=env, shell=shell, text=True, errors="replace", start_new_session=True,
            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        _running.add(proc)
    try:
        out, err = proc.communicate(stdin, timeout=timeout)
        return proc.returncode, out, err
    except BaseException as exc:
        _kill(proc)
        out, err = proc.communicate()
        if isinstance(exc, subprocess.TimeoutExpired):
            return 124, out, f"{err}\ntimed out after {timeout} seconds"
        raise
    finally:
        with _guard:
            _running.discard(proc)


def _kill(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def stop_all():
    """For a signal handler: end every turn in progress and let none start."""
    global _stopping
    _stopping = True
    for proc in list(_running):
        _kill(proc)


class CliBackend:
    """One command per turn. The thread is in the prompt, so no session has to stay alive."""

    def check(self, team):
        missing = sorted({m["kind"] for m in team if shutil.which(m["kind"]) is None})
        if missing:
            raise comm.CommError(f"Not on PATH: {', '.join(missing)}. Install it, or choose others with --team.")

    @staticmethod
    def command(member, prompt, write, extra_dirs=()):
        """(argv, stdin). The builder edits files and the workflow runs the checks, so nobody is offered a shell.

        Codex has no other way to read files; its own sandbox limits what that shell can write."""
        kind, model = member["kind"], member.get("model")
        if kind == "claude":
            cmd = ["claude", "-p", "--no-session-persistence", "--strict-mcp-config",
                   "--tools", "Read,Grep,Glob,Edit,Write" if write else "Read,Grep,Glob"]
            cmd += ["--permission-mode", "acceptEdits"] if write else []
        elif kind == "pi":
            # The user's own extensions stay on, since they may hold the login. --tools limits
            # pi's own tools, but a provider that brings its own (pi-antigravity does) ignores it: flow.tidy and the
            # check for edits during review are what cover that.
            cmd = ["pi", "-p", "--no-session", "--no-approve", "--no-mcp",
                   "--tools", "read,grep,find,ls,edit,write" if write else "read,grep,find,ls"]
        elif kind == "codex":
            # `apps` are connections to outside services, which a turn has no use for.
            cmd = ["codex", "exec", "--ephemeral", "--skip-git-repo-check", "--color", "never", "--disable", "apps",
                   # A saved rule such as "always allow make" would run outside the sandbox.
                   "--ignore-rules", "--sandbox", "workspace-write" if write else "read-only"]
        else:
            cmd = ["agy", "--mode", "accept-edits" if write else "plan", "--print-timeout", f"{TURN_SECONDS}s"]
        if extra_dirs and kind in ("claude", "codex", "agy"):
            for d in extra_dirs:
                cmd += ["--add-dir", str(d)]
        if model:
            cmd += ["--model", model]
        if kind == "claude":
            return cmd, prompt
        if kind == "codex":
            return [*cmd, "-"], prompt
        return (cmd + [prompt] if kind == "pi" else cmd + ["-p", prompt]), None

    def turn(self, member, prompt, cwd, write, seconds=TURN_SECONDS + 15, extra_dirs=()):
        cmd, stdin = self.command(member, prompt, write, extra_dirs=extra_dirs)
        # SWARM_TURN keeps this project's own plugins quiet inside the agents they start.
        env = {**os.environ, "AGENT_COMM_HOOKS": "0", "SWARM_TURN": "1"}
        code, out, err = run(cmd, cwd, seconds, stdin, env)
        if code != 0 or not out.strip():
            detail = (err.strip() or out.strip() or "no output").splitlines()[-1]
            if member.get("model") and re.search(r"model", detail, re.I):
                raise comm.CommError(
                    f"{member['name']} failed: {comm._printable(detail)}. Does {member['kind']} have a model named "
                    f"{member['model']}? `capabilities` lists them, and `team` sets another team for the next solve.")
            raise comm.CommError(
                f"{member['name']} failed (exit {code}): {comm._printable(detail)}. "
                f"Does `{member['kind']}` answer when you run it yourself?")
        return out.strip()

    def where(self, member):
        return None


def _parse_agy_models(text):
    """`agy models` prints an id, then a tab or a gap, then a name, with a spinner in front."""
    rows = (re.split(r"\t|\s{2,}", line.strip()) for line in _ANSI_RE.sub("", text).replace("\r", "\n").splitlines())
    ids = [r[0] for r in rows if len(r) > 1 and _MODEL_RE.fullmatch(r[0]) and re.search(r"[-.]", r[0])]
    return list(dict.fromkeys(ids))


def _parse_pi_models(text):
    """`pi --list-models` prints a table that starts with provider and model; pi takes them as provider/model."""
    rows = [line.split() for line in _ANSI_RE.sub("", text).splitlines()]
    head = next((i for i, r in enumerate(rows) if r[:2] == ["provider", "model"]), len(rows))
    ids = [f"{r[0]}/{r[1]}" for r in rows[head + 1:] if len(r) > 2]
    return list(dict.fromkeys(i for i in ids if _MODEL_RE.fullmatch(i)))


def _parse_codex_models(text):
    """`codex debug models` prints its catalog as JSON; the ones marked `list` are what its own picker shows."""
    try:
        ids = [m["slug"] for m in json.loads(text)["models"] if m.get("visibility") == "list"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []
    return list(dict.fromkeys(i for i in ids if isinstance(i, str) and _MODEL_RE.fullmatch(i)))


LISTS = {"agy": (["agy", "models"], _parse_agy_models), "pi": (["pi", "--list-models"], _parse_pi_models),
         "codex": (["codex", "debug", "models"], _parse_codex_models)}


def capabilities(kind, seconds=LIST_SECONDS):
    """The models an agent offers, from the agent itself: {models, source: live|default, error}. Reads no settings."""
    if kind not in LISTS:
        return {"models": list(CLAUDE_MODELS), "source": "default", "error": None}
    cmd, parse = LISTS[kind]
    # An empty folder: a repository's own extensions have no say in what is listed.
    with tempfile.TemporaryDirectory(prefix="swarm-models-") as folder:
        try:
            code, out, err = run(cmd, folder, seconds,
                                 env={**os.environ, "AGENT_COMM_HOOKS": "0", "SWARM_TURN": "1"})
        except OSError as exc:
            return {"models": [], "source": "live", "error": str(exc)}
    models = parse(out) if code == 0 else []
    why = None if models else comm._printable(((err.strip() or out.strip() or "no output").splitlines())[-1], 200)
    return {"models": models, "source": "live", "error": why}


def unknown_model(member):
    """What is wrong with this model name, or None. Only an agent that lists its models can be asked."""
    model = member["model"]
    if not model or member["kind"] not in LISTS:
        return None
    known = capabilities(member["kind"], 10)["models"]
    # pi also takes a name without its provider, and a thinking level after a colon.
    if not known or any(model in (k, k.rpartition("/")[2]) or model.startswith(f"{k}:") for k in known):
        return None
    near = difflib.get_close_matches(model, known, 1, 0.5)
    return (f"{member['kind']} does not list a model named {comm._printable(model)}."
            + (f" Did you mean {member['kind']}:{near[0]}?" if near else "")
            + f" `capabilities {member['kind']}` shows them all.")


def try_out(member, write):
    """One real turn in an empty folder: what is wrong with this agent, or None."""
    task = "Create a file named ready.txt that contains the word ready. Then reply" if write else "Reply"
    with tempfile.TemporaryDirectory(prefix="swarm-try-") as folder:
        try:
            CliBackend().turn(member, f"{task} with the single word ready.", folder, write, TRY_SECONDS)
        except comm.CommError as exc:
            return str(exc)
        if write and not (Path(folder) / "ready.txt").is_file():
            return (f"{member['name']} answers, but did not create the file it was asked for. Allow {member['kind']} "
                    "to edit files without asking, or let another agent build: team lead,builder,reviewer")
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


# The server is on this machine: prompts must not go through a proxy, or follow a redirect elsewhere.
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


class OmnigentBackend:
    """One session per agent on an already running local Omnigent server; each turn wakes it."""

    def __init__(self, url=None, sessions=None, poll=2.0, direct=None):
        self.direct = direct or CliBackend()
        self.url = (url or os.environ.get("SWARM_OMNIGENT_URL") or DEFAULT_URL).rstrip("/")
        self.sessions = {} if sessions is None else sessions
        self.poll = poll
        parsed = urllib.parse.urlparse(self.url)
        if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise comm.CommError(f"Omnigent must be a local http server, not {comm._printable(self.url)}")

    def _req(self, path, data=None):
        req = urllib.request.Request(
            f"{self.url}{path}", None if data is None else json.dumps(data).encode(),
            {"Content-Type": "application/json"},
        )
        try:
            with LOCAL.open(req, timeout=60) as resp:
                raw = resp.read()
        except (urllib.error.URLError, OSError) as exc:
            raise comm.CommError(f"Omnigent request to {self.url} failed: {exc}") from exc
        return json.loads(raw) if raw.strip() else {}

    def check(self, team):
        if shutil.which("omnigent") is None:
            raise comm.CommError("omnigent is not on PATH. Install it, or leave out --omnigent.")
        try:
            self._req("/v1/sessions?limit=1")
        except comm.CommError as exc:
            raise comm.CommError(f"{exc}. Start it with: omnigent start --no-open") from exc

    def _answers(self, sid):
        page = self._req(f"/v1/sessions/{sid}/items?limit=100&order=desc")
        return [
            (i.get("id"), "".join(c.get("text", "") for c in i.get("content") or [] if isinstance(c, dict)))
            for i in page.get("data", []) if i.get("type") == "message" and i.get("role") == "assistant"
        ]

    def turn(self, member, prompt, cwd, write):
        # In a new worktree agy's terminal first asks whether to trust the folder, which fails the Omnigent turn.
        # That answer is the user's, so agy runs as a one-shot command here too. So does codex, to keep its sandbox.
        if member["kind"] in ("agy", "codex"):
            return self.direct.turn(member, prompt, cwd, write)
        sid, before = self.sessions.get(member["name"]), set()
        if sid is None:
            cmd = ["omnigent", "session", "create", "--server", self.url,
                   "--agent", member["kind"], "--workspace", str(cwd), "--title", member["name"],
                   "--message-file", "-", "--json"]
            if member.get("model"):
                cmd += ["--model", member["model"]]
            if member["kind"] == "claude":
                cmd += ["--permission-mode", "auto"]
            code, out, err = run(cmd, cwd, 180, prompt)
            match = re.search(r"\b(?:conv_)?[0-9a-f]{32}\b", out)
            if code != 0 or not match:
                detail = (err.strip() or out.strip() or "no session id").splitlines()[-1]
                raise comm.CommError(f"Omnigent could not start {member['name']}: {comm._printable(detail)}")
            sid = self.sessions[member["name"]] = match.group(0)
        else:
            before = {i for i, _ in self._answers(sid)}
            self._req(f"/v1/sessions/{sid}/events", {
                "type": "message",
                "data": {"role": "user", "content": [{"type": "input_text", "text": prompt}]},
            })
        deadline, last, steady = time.time() + TURN_SECONDS, None, 0
        while time.time() < deadline:
            time.sleep(self.poll)
            status = self._req(f"/v1/sessions/{sid}").get("status")
            fresh = [(i, t) for i, t in self._answers(sid) if i not in before and t.strip()]
            if status == "failed":
                raise comm.CommError(f"{member['name']} failed in Omnigent. Open {self.where(member)}")
            # A session can look idle between steps, so the same answer must hold for two polls.
            steady = steady + 1 if status == "idle" and fresh and fresh[0] == last else 0
            last = fresh[0] if fresh else None
            if steady >= 2:
                return last[1].strip()
        raise comm.CommError(
            f"{member['name']} did not answer in {TURN_SECONDS} seconds. "
            f"It may be waiting for you: {self.where(member)}"
        )

    def where(self, member):
        sid = self.sessions.get(member["name"])
        return f"{self.url}/c/{sid}" if sid else None


def backend(name, sessions=None):
    return OmnigentBackend(sessions=sessions) if name == "omnigent" else CliBackend()
