"""Unit tests for pure-inline Markdown renderer (core/render.py)."""

import json
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import comm  # noqa: E402
import env  # noqa: E402
import render  # noqa: E402
from fakes import Sandbox  # noqa: E402


class RenderTest(Sandbox):
    def _write_run(self, topic: str = "t1", phase: str = "planned", **extra) -> Path:
        root = Path(extra.get("root") or env.board_root(str(self.repo)))
        comm.post(root, topic, "agy", ["all"], "proposal", "1. Do thing\n2. Test thing")
        now = time.time()
        state = {
            "topic": topic,
            "title": "fix auth token",
            "phase": phase,
            "step": "waiting for you",
            "started": now - 120,
            "updated": now - 60,
            "root": str(root),
            "repo": str(self.repo),
            "worktree": str(self.repo),
            "base": "HEAD",
            "backend": "cli",
            "sessions": {},
            "plan_id": "001",
            "plan": "1. Do thing\n2. Test thing",
            "check_exit": 0,
            "review": "LGTM",
            "attempts": 1,
            "files": ["x.py"],
            "team": [
                {"name": "agy-lead", "kind": "agy", "model": None, "role": "lead"},
                {"name": "claude-builder", "kind": "claude", "model": "sonnet", "role": "builder"},
                {"name": "agy-reviewer", "kind": "agy", "model": None, "role": "reviewer"},
            ],
            "objections": {},
            **extra,
        }
        folder = env.state_dir()
        folder.mkdir(parents=True, exist_ok=True)
        p = folder / f"{topic}.json"
        p.write_text(json.dumps(state), encoding="utf-8")
        return p

    def test_empty_board_shows_clean_inline_prompt(self) -> None:
        out = render.board_list(str(self.repo), "/swarm-bridge:board", "/swarm-bridge:swarm", "/swarm-bridge:team")
        self.assertIn("**Swarm Board** (empty)", out)
        self.assertIn("/swarm-bridge:swarm <problem>", out)

    def test_board_list_detail_reply_and_diff(self) -> None:
        patch = Path(self.repo).parent / "t1.patch"
        patch.write_text("diff --git a/x.py b/x.py\n+print('```ok```')\n", encoding="utf-8")
        self._write_run("t1", phase="done", patch=str(patch), dirty_base=True)
        # Also add a plain non-run thread
        root = env.board_root(str(self.repo))
        comm.post(root, "notes", "agy", ["all"], "reply", "hello plain")

        listing = render.board_list(str(self.repo), "/swarm-bridge:board", "/swarm-bridge:swarm", "/swarm-bridge:team")
        self.assertIn("| 1 | `t1` |", listing)
        self.assertIn("| 2 | `notes` | Thread (1 posts) |", listing)

        detail = render.board_detail(str(self.repo), "1", "/swarm-bridge:board", "/swarm-bridge:swarm")
        self.assertIn("**[1] fix auth token** (`t1`)", detail)
        self.assertIn("Uncommitted changes", detail)
        self.assertIn("1. Do thing", detail)
        self.assertIn("/swarm-bridge:board 1 diff", detail)

        diff = render.board_diff(str(self.repo), "1")
        self.assertIn("````diff", diff)  # dynamically fenced because body contains ```
        self.assertIn("+print('```ok```')", diff)

        replied = render.board_reply(str(self.repo), "2", "sounds good", sender="user", board_cmd="/swarm-bridge:board")
        self.assertIn("Posted to **[2] `notes`** (now 2 posts)", replied)
        self.assertIn("sounds good", replied)

    def test_team_view_shows_saved_team_and_presets(self) -> None:
        env.save_team("agy,claude:sonnet,agy")
        env.save_preset("fast", "agy,agy,agy")
        out = render.team_view(str(self.repo), host="agy", team_cmd="/swarm-bridge:team")
        self.assertIn("**Swarm Team**", out)
        self.assertIn("agy,claude:sonnet,agy", out)
        self.assertIn("`fast`", out)

    def test_board_list_caps_at_ten_and_includes_other_repo_active_runs(self) -> None:
        other_repo = Path(self.repo).parent / "other-proj"
        other_repo.mkdir()
        other_root = Path(self.repo).parent / "other-board"
        other_root.mkdir()
        comm.post(other_root, "cross1", "agy", ["all"], "proposal", "cross plan")
        self._write_run("cross1", phase="planned", root=str(other_root), repo=str(other_repo), worktree=str(other_repo))
        root = env.board_root(str(self.repo))
        for i in range(12):
            comm.post(root, f"thread-{i:02d}", "agy", ["all"], "reply", f"msg {i}")
        capped = render.board_list(str(self.repo), "/swarm-bridge:board", "/swarm-bridge:swarm", "/swarm-bridge:team")
        self.assertIn("showing 10 of 13 items", capped)
        self.assertIn("`cross1` (other-proj)", capped)
        self.assertIn("/swarm-bridge:board all", capped)
        full = render.board_list(
            str(self.repo), "/swarm-bridge:board", "/swarm-bridge:swarm", "/swarm-bridge:team", limit=0
        )
        self.assertIn("**Swarm Board** (13 items)", full)
        self.assertNotIn("/swarm-bridge:board all", full)


if __name__ == "__main__":
    unittest.main()
