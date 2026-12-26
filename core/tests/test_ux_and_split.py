"""Tests for Track A (presets, agy default, lazy worktree, watch_window) and Track B (complexity-gated SPLIT)."""

import json
import unittest
from pathlib import Path
from unittest import mock

from fakes import Sandbox, env, flow, git


class PresetsAndConfigTest(Sandbox):
    def test_presets_and_watch_window_survive_team_auto(self):
        self.assertEqual(self.swarm("team", "save", "regular", "agy,claude:sonnet,agy")[0], 0)
        self.assertEqual(self.swarm("team", "use", "regular")[0], 0)
        self.assertEqual(self.swarm("team", "window", "on")[0], 0)
        self.assertEqual(env.saved_team(), "agy,claude:sonnet,agy")
        self.assertTrue(env.watch_window_enabled())
        # `team auto` clears only `team`, keeping presets and watch_window intact.
        self.assertEqual(self.swarm("team", "auto")[0], 0)
        self.assertIsNone(env.saved_team())
        self.assertEqual(env.saved_presets(), {"regular": "agy,claude:sonnet,agy"})
        self.assertTrue(env.watch_window_enabled())
        self.assertEqual(self.swarm("team", "window", "off")[0], 0)
        self.assertFalse(env.watch_window_enabled())
        self.assertEqual(self.swarm("team", "delete", "regular")[0], 0)
        self.assertEqual(env.saved_presets(), {})

    def test_reserved_preset_names_are_rejected(self):
        for bad in ("agy", "claude", "none", "auto", "save", "123", "bad name"):
            self.assertEqual(self.swarm("team", "save", bad, "agy,claude")[0], 1, bad)

    def test_saved_team_starts_immediately_without_interview(self):
        env.save_team("agy,claude:sonnet,agy")
        code, out, _ = self.swarm("solve", "fix bug", "--topic", "t1", "--host", "agy", "--background")
        self.assertEqual((code, out.strip()), (0, "topic=t1"))
        self.assertNotEqual(self.state()["phase"], "asking")
        self.assertTrue(Path(self.state()["worktree"]).is_dir())

    def test_zero_slug_commands_and_distinct_cancel_key(self):
        self.swarm("solve", "fix bug", "--topic", "t1", "--host", "agy", "--background")
        # Answer without naming topic slug auto-picks sole waiting run.
        self.assertEqual(self.swarm("answer", "1")[0], 0)
        self.assertEqual(self.state("t1")["phase"], "discarded")
        self.assertEqual(self.state("t1")["team"], [])  # no phantom team on no-swarm runs
        # Remarks rejected on discarded run.
        self.assertEqual(self.swarm("say", "t1", "hello")[0], 1)
        # Cancel uses key 'k', Drop uses key 'x' (no collision).
        running_keys = {a["id"]: a["key"] for a in self.status("t1")["actions"]}
        self.assertNotIn("cancel", running_keys)
        from fakes import swarm as swarm_mod
        self.assertEqual({a["id"]: a["key"] for a in swarm_mod.actions(self.state("t1"), True)}["cancel"], "k")

    def test_preset_name_can_be_used_as_answer_or_flag(self):
        env.save_preset("duo", "agy,claude:sonnet")
        self.swarm("solve", "fix bug", "--topic", "t1", "--host", "agy", "--background")
        self.assertEqual(self.swarm("answer", "t1", "duo")[0], 0)
        self.assertEqual([m["name"] for m in self.state()["team"]], ["agy-lead", "claude-builder"])
        self.assertTrue(Path(self.state()["worktree"]).is_dir())

    def test_watch_if_enabled_does_not_open_window_by_default(self):
        with mock.patch("subprocess.Popen") as popen:
            code, out, _ = self.swarm("watch", "--window", "--if-enabled")
        self.assertEqual(code, 0)
        self.assertIn("watch_window is off", out)
        popen.assert_not_called()

    def test_cleanup_does_not_delete_uncreated_branch(self):
        git(self.repo, "branch", "solve/t1")
        self.swarm("solve", "fix bug", "--topic", "t1", "--host", "agy", "--background")
        self.assertFalse(self.state()["worktree_made"])
        self.swarm("answer", "t1", "none")
        branches = git(self.repo, "branch", "--list", "solve/t1").strip()
        self.assertIn("solve/t1", branches)


class SplitAndParallelBuildTest(Sandbox):
    def test_parse_split_validates_disjoint_repo_relative_paths(self):
        valid = "Goal: big refactor\n\nSPLIT\n- core/a.py, core/b.py | update core\n- ui/app.ts | update ui\n"
        parsed = flow.parse_split(valid)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["paths"], ["core/a.py", "core/b.py"])
        self.assertEqual(parsed[1]["paths"], ["ui/app.ts"])

        # Rejects single workstream, >3 workstreams, overlaps, parent/child overlaps, and unsafe paths.
        for bad in (
            "Goal: simple",
            "SPLIT\n- a.py | only one",
            "SPLIT\n- a.py | 1\n- b.py | 2\n- c.py | 3\n- d.py | 4",
            "SPLIT\n- src/a.py | 1\n- src/a.py | 2",
            "SPLIT\n- src | 1\n- src/a.py | 2",
            "SPLIT\n- ../escape.py | 1\n- b.py | 2",
            "SPLIT\n- /abs/path.py | 1\n- b.py | 2",
            "SPLIT\n- src/* | 1\n- src/a.py | 2",
            "SPLIT\n- src/\x1b[31ma.py | 1\n- b.py | 2",
            "SPLIT\n- a.py | 1\n- b.py | 2\n\n- c.py | 3",
        ):
            self.assertEqual(flow.parse_split(bad), [], bad)
        # Actual filenames with brackets under an allowed directory still match scope.
        self.assertTrue(flow._in_scope("app/[id]/page.tsx", ["app"]))

    def test_approve_parallel_rejected_without_split_and_runs_with_split(self):
        self.plan("--check", "true")
        self.assertEqual(self.swarm("approve", "--parallel", "t1")[0], 1)

        # Inject a valid 2-workstream split matching the fake builder's outputs and approve --parallel.
        state_path = env.state_dir() / "t1.json"
        data = json.loads(state_path.read_text(encoding="utf-8"))
        data["split"] = [
            {"paths": ["new.txt"], "task": "create new.txt"},
            {"paths": ["data.bin"], "task": "create data.bin"},
        ]
        state_path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
        code, out, err = self.swarm("approve", "--parallel", "t1")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.state()["phase"], "done")
        self.assertTrue(self.status()["ready"])
        # Both builder-1 and builder-2 posted done messages on the board.
        done_posters = {m["from"] for m in self.board() if m["type"] == "done"}
        self.assertTrue(any(p.endswith("-builder-1") for p in done_posters), done_posters)
        self.assertTrue(any(p.endswith("-builder-2") for p in done_posters), done_posters)

    def test_parallel_out_of_scope_edit_marks_result_not_ready(self):
        self.plan("--check", "true")
        state_path = env.state_dir() / "t1.json"
        data = json.loads(state_path.read_text(encoding="utf-8"))
        data["split"] = [
            {"paths": ["new.txt"], "task": "create new.txt"},
            {"paths": ["other.txt"], "task": "create other.txt"},
        ]
        state_path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
        code, out, _ = self.swarm("approve", "--parallel", "t1")
        self.assertEqual(code, 1)
        self.assertIn("outside SPLIT scopes: data.bin", out)
        self.assertFalse(self.status()["ready"])


if __name__ == "__main__":
    unittest.main()
