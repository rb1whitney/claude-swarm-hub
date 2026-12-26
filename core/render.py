#!/usr/bin/env python3
"""Pure-inline Markdown renderer for Swarm Bridge (shared by agy, claude, pi).

Renders board lists, run/thread details, unified diffs, inline replies, and team summaries
directly as clean Markdown for chat scrollback — zero external windows, zero side panes.
"""

import argparse
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import comm  # noqa: E402
import env  # noqa: E402
import swarm  # noqa: E402

PLAN_LIMIT = 6_000
DIFF_LIMIT = 40_000
POST_BODY_LIMIT = 400
DEFAULT_POSTS = 8
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def _clean(text: str) -> str:
    """Strip ANSI escapes and non-printable control characters except newlines/tabs."""
    s = _ANSI_RE.sub("", str(text or ""))
    return "".join(ch for ch in s if ch in "\n\t" or (ord(ch) >= 32 and ord(ch) != 127))


def _cell(text: str, limit: int = 40) -> str:
    """Single-line Markdown table cell."""
    one = " ".join(_clean(text).split()).replace("|", "\\|")
    return one if len(one) <= limit else one[: limit - 1] + "…"


def _fence(text: str, lang: str = "") -> str:
    """Wrap text in a backtick fence longer than any run of backticks inside it."""
    longest = max((len(m.group(0)) for m in re.finditer(r"`+", text)), default=0)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}{lang}\n{text.rstrip()}\n{ticks}"


def _ago(ts: float | str | None, now: float | None = None) -> str:
    if not ts:
        return "-"
    now = time.time() if now is None else now
    if isinstance(ts, str):
        # ISO timestamp from comm.py posts, e.g. 2026-12-25T18:59:29Z
        return ts.replace("T", " ")[:16]
    diff = max(0, int(now - float(ts)))
    if diff < 60:
        return f"{diff}s ago"
    if diff < 3600:
        return f"{diff // 60}m ago"
    if diff < 86400:
        return f"{diff // 3600}h ago"
    return f"{diff // 86400}d ago"


def _team_label(team: list[dict]) -> str:
    if not team:
        return "-"
    parts = []
    for m in team:
        kind = m.get("kind") or m.get("name", "?")
        model = m.get("model")
        parts.append(f"{kind}:{model}" if model else str(kind))
    return ", ".join(parts)


def board_items(cwd: str = ".") -> list[dict]:
    """Ordered list of runs (cwd + active runs from other repos, newest first) then plain threads."""
    root = env.board_root(cwd)
    here_runs = swarm.runs(root)
    seen_topics: set[str] = {s["topic"] for s in here_runs}
    all_runs = list(here_runs)
    for st in swarm.runs(root, everywhere=True):
        if st["topic"] in seen_topics:
            continue
        if swarm.is_running(st) or st.get("phase") in ("asking", "planned", "done"):
            seen_topics.add(st["topic"])
            all_runs.append(st)
    all_runs.sort(key=lambda s: float(s.get("updated", 0)), reverse=True)
    run_topics: set[str] = set()
    items: list[dict] = []
    for st in all_runs:
        info = swarm.describe(st)
        run_topics.add(info["topic"])
        st_root = str(st.get("root", ""))
        repo_name = Path(st["repo"]).name if st.get("repo") and st_root != str(root) else ""
        items.append({
            "index": len(items) + 1,
            "topic": info["topic"],
            "is_run": True,
            "info": info,
            "state": st,
            "root": Path(st_root) if st_root else root,
            "repo_tag": repo_name,
            "updated": st.get("updated"),
        })
    try:
        key = comm.board_key(root)
    except (comm.CommError, OSError):
        key = None
    plain_dirs = []
    if root.is_dir():
        for d in sorted(root.iterdir()):
            if not d.is_dir() or d.is_symlink() or not comm.TOPIC_RE.match(d.name):
                continue
            if d.name in run_topics:
                continue
            try:
                msgs = [m for m in comm.messages(d) if comm.trusted(key, m)]
                roster = comm.status(d, d.name)["roster"]
            except (comm.CommError, OSError):
                continue
            last = msgs[-1].get("ts") if msgs else None
            plain_dirs.append((last or "", d.name, msgs, roster))
    plain_dirs.sort(key=lambda t: t[0], reverse=True)
    for last, name, msgs, roster in plain_dirs:
        items.append({
            "index": len(items) + 1,
            "topic": name,
            "is_run": False,
            "root": root,
            "repo_tag": "",
            "posts": len(msgs),
            "roster": [r["name"] for r in roster],
            "updated": last,
        })
    return items


def resolve_target(cwd: str, selector: str) -> dict:
    """Resolve 1-based index, exact topic slug, or unique topic prefix."""
    items = board_items(cwd)
    if not items:
        raise comm.CommError("Board is empty. Start a run first.")
    sel = selector.strip()
    if sel.isdigit():
        idx = int(sel)
        if 1 <= idx <= len(items):
            return items[idx - 1]
        raise comm.CommError(f"No board item #{idx} (board has {len(items)} item(s)).")
    for item in items:
        if item["topic"] == sel:
            return item
    matches = [item for item in items if item["topic"].startswith(sel)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        names = ", ".join(m["topic"] for m in matches[:5])
        raise comm.CommError(f"Ambiguous topic '{_clean(sel)}': matches {names}.")
    raise comm.CommError(f"Unknown board topic '{_clean(sel)}'.")


def board_list(
    cwd: str = ".",
    board_cmd: str = "/swarm-board",
    swarm_cmd: str = "/swarm",
    team_cmd: str = "/swarm-team",
    limit: int = 10,
) -> str:
    items = board_items(cwd)
    if not items:
        return (
            "**Swarm Board** (empty)\n\n"
            f"Start: `{swarm_cmd} <problem>` | Team: `{team_cmd}`"
        )
    now = time.time()
    shown = items if limit <= 0 else items[:limit]
    header = (
        f"**Swarm Board** (showing {len(shown)} of {len(items)} items)"
        if len(shown) < len(items)
        else f"**Swarm Board** ({len(items)} item{'s' if len(items) != 1 else ''})"
    )
    lines = [
        header,
        "",
        "| # | Topic | Phase | Team | Updated |",
        "| --- | --- | --- | --- | --- |",
    ]
    for it in shown:
        tag = f" ({it['repo_tag']})" if it.get("repo_tag") else ""
        if it["is_run"]:
            info = it["info"]
            phase = _cell(info["label"], 22)
            team = _cell(_team_label(info["team"]), 28)
            updated = _ago(it["updated"], now)
        else:
            phase = f"Thread ({it['posts']} posts)"
            team = _cell(", ".join(it["roster"]) or "-", 28)
            updated = _ago(it["updated"], now)
        lines.append(f"| {it['index']} | `{_cell(it['topic'], 32)}`{tag} | {phase} | {team} | {updated} |")
    footer = f"Open: `{board_cmd} 1` | Diff: `{board_cmd} 1 diff` | Reply: `{board_cmd} 1 say <msg>`"
    if len(shown) < len(items):
        footer += f" | All: `{board_cmd} all`"
    lines.extend(["", footer])
    return "\n".join(lines)


def _format_posts(root: Path, topic: str, limit: int = DEFAULT_POSTS) -> tuple[int, list[str]]:
    tdir = comm._topic_dir(root, topic)
    if not tdir.is_dir():
        return 0, []
    key = comm.board_key(root)
    msgs = [m for m in comm.messages(tdir) if comm.trusted(key, m)]
    total = len(msgs)
    tail = msgs[-limit:] if limit > 0 else msgs
    out: list[str] = []
    for m in tail:
        mid = _clean(m.get("id", "?"))
        sender = _clean(m.get("from", "?"))
        mtype = _clean(m.get("type", "msg"))
        body = " ".join(_clean(m.get("body", "")).split())
        if len(body) > POST_BODY_LIMIT:
            body = body[: POST_BODY_LIMIT - 1] + "…"
        out.append(f"- `[{mid}]` **{sender}** ({mtype}): {body}")
    return total, out


def _action_hints(info: dict, idx: int, board_cmd: str, swarm_cmd: str) -> str:
    hints: list[str] = []
    enabled = {a["id"] for a in info.get("actions", []) if a.get("enabled")}
    if "approve" in enabled:
        hints.append(f"`{swarm_cmd} approve {idx}`")
    if "approve-parallel" in enabled:
        hints.append(f"`{swarm_cmd} approve {idx} --parallel`")
    if "apply" in enabled:
        hints.append(f"`{swarm_cmd} apply {idx}`")
    if "diff" in enabled:
        hints.append(f"`{board_cmd} {idx} diff`")
    if "answer" in enabled:
        hints.append(f"`{swarm_cmd} answer {idx} <reply>`")
    if "change" in enabled:
        hints.append(f"`{swarm_cmd} change {idx} <edits>`")
    if "say" in enabled:
        hints.append(f"`{board_cmd} {idx} say <msg>`")
    if "cancel" in enabled:
        hints.append(f"`{swarm_cmd} cancel {idx}`")
    if "discard" in enabled:
        hints.append(f"`{swarm_cmd} discard {idx}`")
    return " | ".join(hints)


def board_detail(
    cwd: str,
    selector: str,
    board_cmd: str = "/swarm-board",
    swarm_cmd: str = "/swarm",
    limit: int = DEFAULT_POSTS,
) -> str:
    it = resolve_target(cwd, selector)
    root = it.get("root") or env.board_root(cwd)
    idx = it["index"]
    topic = it["topic"]
    lines: list[str] = []

    if it["is_run"]:
        info = it["info"]
        team = _team_label(info["team"])
        lines.append(f"**[{idx}] {_clean(info['title'])}** (`{topic}`) — {info['label']} ({team})")
        if info.get("dirty_base"):
            lines.append("> Note: Uncommitted changes existed in checkout when this run started (excluded from diff).")
        if info.get("error"):
            lines.append(f"\n**Error:** {_clean(info['error'])}")
        if info.get("questions"):
            lines.append("\n**Questions:**")
            for q in info["questions"]:
                lines.append(f"- {_clean(q)}")
        if info.get("plan"):
            plan = _clean(info["plan"]).strip()
            if len(plan) > PLAN_LIMIT:
                plan = plan[:PLAN_LIMIT] + f"\n\n[Truncated at {PLAN_LIMIT} chars.]"
            lines.append("\n**Plan:**\n" + plan)
        if info.get("review"):
            lines.append("\n**Review:**\n" + _clean(info["review"]).strip()[:2000])
    else:
        roster = ", ".join(it["roster"]) or "-"
        lines.append(f"**[{idx}] `{topic}`** — Thread ({it['posts']} posts, roster: {roster})")

    total, posts = _format_posts(root, topic, limit=limit)
    if posts:
        shown = len(posts)
        label = f"last {shown} of {total}" if shown < total else f"{total}"
        lines.append(f"\n**Posts ({label}):**")
        lines.extend(posts)
    else:
        lines.append("\n_No trusted posts yet._")

    if it["is_run"]:
        actions = _action_hints(it["info"], idx, board_cmd, swarm_cmd)
        if actions:
            lines.append(f"\n**Next:** {actions}")
    else:
        lines.append(f"\n**Reply:** `{board_cmd} {idx} say <msg>`")
    return "\n".join(lines)


def board_diff(cwd: str, selector: str) -> str:
    it = resolve_target(cwd, selector)
    if not it["is_run"]:
        raise comm.CommError(f"`{it['topic']}` is a plain thread, not a solve run (no diff).")
    state = it["state"]
    patch_path = state.get("patch")
    if not patch_path or not Path(patch_path).is_file():
        raise comm.CommError(f"No diff yet for `{it['topic']}` (phase: {state.get('phase')}).")
    raw = _clean(Path(patch_path).read_text(encoding="utf-8", errors="replace"))
    note = ""
    if len(raw) > DIFF_LIMIT:
        raw = raw[:DIFF_LIMIT]
        note = f"\n\n_[Truncated to first {DIFF_LIMIT} chars.]_"
    return f"**Diff for [{it['index']}] `{it['topic']}`**\n\n{_fence(raw, 'diff')}{note}"


def board_reply(
    cwd: str,
    selector: str,
    text: str,
    sender: str = "user",
    board_cmd: str = "/swarm-board",
) -> str:
    body = text.strip()
    if not body:
        raise comm.CommError("Reply text is empty.")
    it = resolve_target(cwd, selector)
    root = it.get("root") or env.board_root(cwd)
    tdir = comm._topic_dir(root, it["topic"])
    if not tdir.is_dir():
        raise comm.CommError(f"Board directory for `{it['topic']}` does not exist.")
    comm.post(root, it["topic"], sender, ["all"], "reply", body)
    total, posts = _format_posts(root, it["topic"], limit=5)
    lines = [
        f"Posted to **[{it['index']}] `{it['topic']}`** (now {total} posts):",
        "",
        *posts,
        "",
        f"Inspect full thread: `{board_cmd} {it['index']}`",
    ]
    return "\n".join(lines)


def team_view(cwd: str = ".", host: str | None = None, team_cmd: str = "/swarm-team") -> str:
    saved = env.saved_team()
    presets = env.saved_presets()
    installed = env.installed()
    lines = ["**Swarm Team**", ""]
    if saved:
        lines.append(f"- **Saved team:** {env.describe(env.parse_team(saved))} (`{saved}`)")
    else:
        lines.append("- **Saved team:** none (asks single-agent vs team on every run)")
    if presets:
        preset_str = ", ".join(f"`{k}` ({v})" for k, v in sorted(presets.items()))
        lines.append(f"- **Presets:** {preset_str}")
    else:
        lines.append("- **Presets:** none saved")
    lines.append(f"- **Installed agents:** {', '.join(installed) if installed else 'none detected'}")
    lines.extend([
        "",
        f"Use preset: `{team_cmd} use <name>` | Set: `{team_cmd} <lead,build,review>` | "
        f"Auto: `{team_cmd} auto` | Retro: `{team_cmd} retro`",
    ])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="render.py", description="Pure-inline Markdown renderer for Swarm Bridge")
    ap.add_argument("--cwd", default=".")
    ap.add_argument("--board-cmd", default="/swarm-board")
    ap.add_argument("--swarm-cmd", default="/swarm")
    ap.add_argument("--team-cmd", default="/swarm-team")
    ap.add_argument("--sender", default="user")
    ap.add_argument("--host", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_board = sub.add_parser("board")
    p_board.add_argument("target", nargs="?")
    p_board.add_argument("action", nargs="?")
    p_board.add_argument("rest", nargs="*")

    p_diff = sub.add_parser("diff")
    p_diff.add_argument("target")

    p_say = sub.add_parser("say")
    p_say.add_argument("target")
    p_say.add_argument("text", nargs="+")

    sub.add_parser("team")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "board":
            if not args.target:
                print(board_list(args.cwd, args.board_cmd, args.swarm_cmd, args.team_cmd))
            elif args.target == "all" and not args.action:
                print(board_list(args.cwd, args.board_cmd, args.swarm_cmd, args.team_cmd, limit=0))
            elif args.action == "diff":
                print(board_diff(args.cwd, args.target))
            elif args.action in ("say", "reply"):
                print(board_reply(args.cwd, args.target, " ".join(args.rest), args.sender, args.board_cmd))
            elif args.action:
                raise comm.CommError(f"Unknown board action '{_clean(args.action)}'. Use `diff` or `say <msg>`.")
            else:
                print(board_detail(args.cwd, args.target, args.board_cmd, args.swarm_cmd))
        elif args.cmd == "diff":
            print(board_diff(args.cwd, args.target))
        elif args.cmd == "say":
            print(board_reply(args.cwd, args.target, " ".join(args.text), args.sender, args.board_cmd))
        elif args.cmd == "team":
            print(team_view(args.cwd, args.host, args.team_cmd))
        return 0
    except comm.CommError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
