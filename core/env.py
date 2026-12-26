"""What the workflow finds out about this machine: repository, board, installed agents, test command."""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import comm

KINDS = ("claude", "pi", "agy", "codex")
# Only Claude gets a model by default, to keep a person's most expensive default out of a three-agent run.
DEFAULT_MODELS = {"claude": "sonnet"}
ROLES = ("lead", "builder", "reviewer", "advisor", "advisor2")
CONFIG = "~/.config/agent-comm/swarm.json"


def git(cwd, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        raise comm.CommError(f"git {args[0]} failed: {comm._printable(r.stderr.strip())}")
    return r.stdout


def repo_top(cwd):
    try:
        return Path(git(cwd, "rev-parse", "--show-toplevel").strip())
    except (comm.CommError, OSError):
        return None


def board_root(cwd):
    """One board per repository: subfolders and linked worktrees share the main checkout's board."""
    named = os.environ.get("AGENT_COMM_ROOT")
    if named:
        path = Path(named).expanduser()
        return path if path.is_absolute() else Path(cwd) / path
    return main_checkout(cwd) / ".agent" / "comm"


def main_checkout(cwd):
    base = repo_top(cwd) or Path(cwd)
    try:
        common = Path(cwd, git(cwd, "rev-parse", "--git-common-dir").strip()).resolve()
        if common.name == ".git":
            base = common.parent
    except (comm.CommError, OSError):
        pass
    return base


def state_dir():
    base = Path(os.environ.get("AGENT_COMM_STATE", comm.DEFAULT_STATE_DIR)).expanduser()
    path = base / "swarm" / "solve"
    comm._mkdir(path)
    return path


# --- team ---------------------------------------------------------------------------------------

def config_path():
    return Path(os.environ.get("SWARM_CONFIG", CONFIG)).expanduser()


def read_config():
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise comm.CommError(f"Cannot read {config_path()}: {exc}") from exc
    return data if isinstance(data, dict) else {}


def write_config(data):
    path = config_path()
    if not data:
        path.unlink(missing_ok=True)
    else:
        comm._atomic_write(path, json.dumps(data, indent=2) + "\n")


def saved_team():
    raw = os.environ.get("SWARM_TEAM") or read_config().get("team")
    if not isinstance(raw, str) or not raw.strip():
        return None
    return resolve_team_spec(raw.strip())


def save_team(text):
    data = read_config()
    if text is None:
        data.pop("team", None)
    else:
        data["team"] = text
    write_config(data)


PRESET_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
RESERVED_PRESETS = frozenset({
    *KINDS, "none", "no", "alone", "nobody", "auto",
    "save", "use", "list", "delete", "remove", "clear", "window",
})


def saved_presets():
    raw = read_config().get("presets")
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, str) and v.strip()}


def save_preset(name, text):
    key = name.strip().lower()
    if not PRESET_RE.match(key) or key in RESERVED_PRESETS:
        raise comm.CommError(
            f"Invalid preset name '{comm._printable(name)}'. Use letters/digits/hyphens, not a reserved word."
        )
    parse_team(text)
    data = read_config()
    presets = dict(saved_presets())
    presets[key] = text
    data["presets"] = presets
    write_config(data)
    return key


def delete_preset(name):
    key = name.strip().lower()
    data = read_config()
    presets = dict(saved_presets())
    if key not in presets:
        raise comm.CommError(f"No saved preset named '{comm._printable(name)}'.")
    del presets[key]
    if presets:
        data["presets"] = presets
    else:
        data.pop("presets", None)
    write_config(data)
    return key


def resolve_team_spec(text):
    if not text:
        return text
    presets = saved_presets()
    return presets.get(text.strip().lower(), text)


def installed():
    return [k for k in KINDS if shutil.which(k)]


def parse_team(text):
    """First agent leads, second builds, third reviews (with two, the lead reviews). Others only advise."""
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if not 2 <= len(parts) <= len(ROLES):
        raise comm.CommError("A team is 2 to 5 agents, for example: claude,pi,agy")
    team = []
    for part, role in zip(parts, ROLES, strict=False):
        kind, _, model = (s.strip() for s in part.partition(":"))
        kind = kind.lower()
        if kind not in KINDS:
            raise comm.CommError(f"Unknown agent '{comm._printable(kind)}'. Choose from {', '.join(KINDS)}.")
        model = model or DEFAULT_MODELS.get(kind)
        if model and (model.startswith("-") or any(c.isspace() for c in model)):
            raise comm.CommError(f"Invalid model '{comm._printable(model)}'")
        team.append({"name": f"{kind}-{role}", "kind": kind, "model": model, "role": role})
    return team


def default_lead(host=None, have=None):
    """Antigravity leads by default when installed; otherwise fall back to the active host or first available agent."""
    have = installed() if have is None else have
    if not have:
        raise comm.CommError(f"None of {', '.join(KINDS)} is on PATH, so there is nobody to ask.")
    if "agy" in have:
        return "agy"
    if host in have:
        return host
    return have[0]


def auto_team(host=None, have=None):
    """Antigravity leads by default (falling back if absent) and, if needed, reviews; another agent builds."""
    have = installed() if have is None else have
    me = default_lead(host, have)
    others = [k for k in have if k != me and k != "pi"] + [k for k in have if k == "pi" and k != me]
    order = [me, *others]
    if len(order) == 1:
        order *= 3  # separate sessions, so the reviewer still has not seen the builder's reasoning
    elif len(order) == 2:
        order.append(order[0])
    return ",".join(order[:3])


def spec(team):
    return ",".join(m["kind"] + (f":{m['model']}" if m["model"] else "") for m in team)


NOBODY = ("none", "no", "no swarm", "alone", "nobody")
TEAM_EXAMPLE = "claude:opus,claude:sonnet"


def pays_per_use(kind):
    """True when codex says it is logged in with an API key: every turn then costs money, not plan usage."""
    if kind != "codex" or not shutil.which(kind):
        return False
    try:
        # An empty folder: the repository's own settings have no say in the answer.
        with tempfile.TemporaryDirectory(prefix="swarm-login-") as folder:
            r = subprocess.run([kind, "login", "status"], cwd=folder, capture_output=True, text=True, timeout=10,
                               stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return "api key" in (r.stdout + r.stderr).lower()


def everywhere(kind):
    """The team that one agent makes by itself. Claude offers more than one model without any setup, so it uses two."""
    return "claude:sonnet,claude:sonnet,claude:opus" if kind == "claude" else f"{kind},{kind},{kind}"


EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
EFFORT_RE = re.compile(rf"-({'|'.join(EFFORTS)})$")


def newest(models):
    """[(name, [efforts])]: the newest of each model line, in the agent's own order; `-high` and the like together."""
    found = {}
    for full in models:
        effort = EFFORT_RE.search(full)
        name = full[:effort.start()] if effort else full
        line, version = re.sub(r"\d+", "", name).strip("-."), [int(n) for n in re.findall(r"\d+", name)]
        line = re.sub(r"[-.]{2,}", "-", line)
        if line not in found or version > found[line][0]:
            found[line] = (version, name, [])
        if effort and found[line][1] == name:
            found[line][2].append(effort.group(1))
    return [(name, efforts) for _, name, efforts in found.values()]


def model_lines(kind, models, most=4):
    """The models to pick from, newest of each line only. pi's come per provider: `provider/: model, model`."""
    if kind == "claude":
        return ["haiku (small), sonnet (medium), opus (large)"]
    if not models:
        return ["its own default (it gave no list)"]
    groups = {}
    for name, efforts in newest(models):
        provider, _, short = name.rpartition("/")
        efforts = sorted(efforts, key=EFFORTS.index)
        groups.setdefault(provider, []).append(
            f"{short}-({'|'.join(efforts)})" if len(efforts) > 1 else "-".join([short, *efforts]))
    out = [(f"{provider}/: " if provider else "") + ", ".join(names[:most])
           + (f", and {len(names) - most} more" if len(names) > most else "") for provider, names in groups.items()]
    return out[:4] + ([f"and {len(out) - 4} more providers"] if len(out) > 4 else [])


def who_is_here(host, models, demo=False, saved=None):
    """(lines, teams): concise options for who should work on this. The user decides.

    A demo is there to show a team, so it does not offer to go without one."""
    have = installed()
    if not have:
        return [], []
    me = host if (demo and host in have) else default_lead(host, have)
    paid = {k for k in have if pays_per_use(k)}
    agent_tags = [f"{k} (billed per use)" if k in paid else k for k in have]
    lines = [f"Agents on PATH: {', '.join(agent_tags)}. (`capabilities` lists models)"]
    options = [] if demo else [("none", "single agent (no swarm)")]
    if saved and not demo:
        try:
            saved_desc = describe(parse_team(saved))
        except comm.CommError:
            saved_desc = saved
        options.append((saved, f"saved regular team ({saved_desc})"))
    else:
        only = "sonnet plans and builds, opus reviews" if me == "claude" else "one login"
        options.append((everywhere(me), f"only {me}: {only}"))
        # Prefer another model family before pi (and before pay-per-use agents).
        others = sorted((k for k in have if k != me and k != "pi"), key=lambda k: k in paid)
        if not others and "pi" in have and me != "pi":
            others = ["pi"]
        if others:
            k = others[0]
            names = [
                n if not e else f"{n}-{'medium' if 'medium' in e else e[0]}"
                for n, e in newest(models.get(k) or [])
            ]
            differs = [n for n in names if me != "claude" or not (model_name({"model": n}) or "").startswith("Claude")]
            other = f"{k}:{(differs or names)[0]}" if names else k
            mine = spec(parse_team(f"{me},{me}")).split(",")[0]  # with its default model, if there is one
            options += [(f"{mine},{other}", f"{me} plans & reviews, {k} builds"),
                        (f"{mine},{mine},{other}", f"{me} plans & builds, {k} reviews")]
    seen = {t for t, _ in options}
    for pname, pspec in sorted(saved_presets().items()):
        if pspec not in seen:
            options.append((pspec, f"preset '{pname}'"))
            seen.add(pspec)
    lines += [f"  {i}. {team} — {what}" for i, (team, what) in enumerate(options, 1)]
    lines.append("Reply with a number, preset name, or lead,builder[,reviewer].")
    return lines, [team for team, _ in options]


def choose_team(text=None, host=None):
    return parse_team(resolve_team_spec(text) or saved_team() or auto_team(host))


def describe(team):
    return ", ".join(f"{m['name']}{' [' + m['model'] + ']' if m['model'] else ''}" for m in team)


def model_name(member):
    """The model behind a name, or None when only the agent's own settings know. pi and agy also run Claude models."""
    if not member["model"]:
        return None
    text = member["model"].lower().rsplit("/", 1)[-1]
    claude = re.search(r"opus|sonnet|haiku|fable|mythos", text)
    if claude:
        return f"Claude {claude.group().capitalize()}"
    return EFFORT_RE.sub("", text)


def same_model(team):
    """A warning when builder and reviewer share a model, whatever agent it runs in; None if not, or not known."""
    if len(team) < 2:
        return None
    builder, reviewer = team[1], team[2] if len(team) > 2 else team[0]
    name = model_name(builder)
    if name != model_name(reviewer) or (name is None and builder["kind"] != reviewer["kind"]):
        return None
    other = [k for k in installed() if k not in (builder["kind"], reviewer["kind"])
             and not (k == "claude" and (name or "").startswith("Claude"))]
    idea = f"{other[0]} could review instead" if other else "`capabilities` lists others"
    return f"builder and reviewer both run {name or builder['kind'] + ' with its default model'}, so they can miss " \
           f"the same things; {idea}"


# --- test command and dependencies ---------------------------------------------------------------

def find_check(top):
    """The project's own test command, or None. The plan shows it, so the user approves it too."""
    top = Path(top)
    try:
        scripts = json.loads((top / "package.json").read_text(encoding="utf-8")).get("scripts", {})
        test = scripts.get("test", "")
    except (OSError, ValueError, AttributeError):
        test = ""
    if test and "no test specified" not in test:
        for lock, tool in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lock", "bun run")):
            if (top / lock).exists():
                return f"{tool} test"
        return "npm test"
    if (top / "Cargo.toml").exists():
        return "cargo test"
    if (top / "go.mod").exists():
        return "go test ./..."
    if any((top / f).exists() for f in ("pyproject.toml", "setup.py", "pytest.ini", "tox.ini", "tests", "test")):
        # This runs before the user approves anything, so never start a python that came with the repository.
        python = next((f"{v}/bin/python" for v in (".venv", "venv")
                       if os.access(top / v / "bin/python", os.X_OK) and not git(top, "ls-files", "--", v).strip()),
                      "python3")
        has_pytest = subprocess.run([top / python if "/" in python else python, "-c", "import pytest"],
                                    capture_output=True, cwd="/").returncode == 0
        uses_pytest = any((top / f).exists() for f in ("pytest.ini", "conftest.py", "tests/conftest.py"))
        if has_pytest:
            return f"{python} -m pytest -q"
        if not uses_pytest and any(top.glob("test*/test_*.py")):
            folder = next(top.glob("test*/test_*.py")).parent.name
            return f"{python} -m unittest discover -s {shlex.quote(folder)}"
        return None
    try:
        makefile = (top / "Makefile").read_text(encoding="utf-8", errors="replace")
    except OSError:
        makefile = ""
    return "make test" if any(line.startswith("test:") for line in makefile.splitlines()) else None


PACKAGES = ("node_modules", ".venv", "venv")


def is_package_link(top, worktree, name):
    """The link that link_dependencies made, still pointing where it did."""
    link = Path(worktree) / name
    return name in PACKAGES and link.is_symlink() and link.resolve() == (Path(top) / name).resolve()


def link_dependencies(top, worktree):
    """A fresh worktree has no installed packages, so most test commands would fail before testing anything."""
    for name in PACKAGES:
        source, target = Path(top) / name, Path(worktree) / name
        if source.is_dir() and not target.exists() and not git(top, "ls-files", "--", name).strip():
            target.symlink_to(source, target_is_directory=True)


# --- doctor -------------------------------------------------------------------------------------

def _version(kind):
    try:
        r = subprocess.run([kind, "--version"], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
        return (r.stdout.strip() or r.stderr.strip()).splitlines()[0][:60]
    except (OSError, subprocess.SubprocessError, IndexError):
        return "installed, but --version gave no answer"


def doctor(cwd, host=None, team=None):
    """List of {level: ok|warn|fail, name, text}. Reads only; nothing is created or changed."""
    out = []

    def add(level, name, text):
        out.append({"level": level, "name": name, "text": text})

    ok = sys.version_info >= (3, 11)
    add("ok" if ok else "fail", "python", f"{sys.version.split()[0]}{'' if ok else ', but 3.11 or newer is needed'}")
    have = installed()
    for kind in KINDS:
        if kind in have:
            add("ok", kind, _version(kind) + (", logged in with an API key: billed per use" if pays_per_use(kind)
                                              else ""))
        else:
            add("warn", kind, "not on PATH; the others do its part")
    if not have:
        add("fail", "agents", "install at least one of Claude Code, pi, Antigravity CLI or Codex CLI")
    top = repo_top(cwd)
    if top is None:
        add("fail", "repository", "this folder is not in a git repository; solve works in one (git init, then commit)")
    else:
        try:
            git(top, "rev-parse", "HEAD")
            dirty = bool(git(top, "status", "--porcelain").strip())
            add("ok", "repository", f"{top}{' (uncommitted changes are left out of a solve)' if dirty else ''}")
        except comm.CommError:
            add("fail", "repository", f"{top} has no commit yet; make one first")
        check = find_check(top)
        add("ok" if check else "warn", "tests",
            f"will run: {check}" if check else "no test command found; add one with --check \"your command\"")
    if have:
        try:
            chosen = choose_team(team, host)
            asks = not (team or saved_team())
            add("ok", "team", "not chosen yet; the next solve asks" if asks else describe(chosen))
            if not asks and same_model(chosen):
                add("warn", "models", same_model(chosen))
        except comm.CommError as exc:
            add("fail", "team", str(exc))
    root = board_root(cwd)
    if comm._is_synced(root):
        add("warn", "board", f"{root} is in a synced folder; set AGENT_COMM_ROOT to a local one")
    else:
        add("ok", "board", str(root))
    try:
        key = comm.load_key()
        add("ok", "signing", "on" if key else "off; optional, for boards that others can write to (swarm.py sign)")
    except comm.CommError as exc:
        add("fail", "signing", str(exc))
    return out
