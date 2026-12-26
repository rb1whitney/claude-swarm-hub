"""Choosing a team and a test command, first-run help, and messages that say what to do next."""

import contextlib
import io
import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from fakes import Sandbox, comm, env, flow, git, swarm


class TeamTest(Sandbox):
    def test_picks_from_what_is_installed_and_lets_the_host_lead(self):
        for have, host, want in ((["claude", "pi", "agy", "codex"], "agy", "agy,claude,codex"),
                                 (["claude", "pi", "agy", "codex"], "claude", "agy,claude,codex"),
                                 (["claude", "pi"], "pi", "pi,claude,pi"), (["agy"], None, "agy,agy,agy")):
            self.assertEqual(env.auto_team(host, have), want)
        with self.assertRaisesRegex(comm.CommError, "nobody to ask"):
            env.auto_team(None, [])

    def test_one_agent_gets_three_separate_names(self):
        names = [m["name"] for m in env.parse_team("agy,agy,agy")]
        self.assertEqual(names, ["agy-lead", "agy-builder", "agy-reviewer"])

    def test_bad_teams_are_refused_before_anything_starts(self):
        for bad in ("claude", "claude,nobody", "claude:-x,pi", "claude:a b,pi", "pi,pi,pi,pi,pi,pi"):
            self.assertEqual(self.swarm("team", bad)[0], 1, bad)
        self.assertFalse(env.config_path().exists())

    def test_saved_team_is_used_until_auto(self):
        self.swarm("team", "agy,claude:haiku")
        self.assertEqual(env.describe(env.choose_team()), "agy-lead, claude-builder [haiku]")
        out = self.swarm("team", "auto")[1]
        self.assertIn("not saved", out)
        self.assertNotIn("pi-builder", out)

    def test_claude_never_runs_on_the_default_model_unasked(self):
        self.assertEqual(env.parse_team("claude,pi")[0]["model"], "sonnet")
        self.assertIsNone(env.parse_team("claude,pi")[1]["model"])


class ArgumentOrderTest(Sandbox):
    def test_text_may_follow_the_options(self):
        """All three plugins call `change <topic> --background ... -`, which Python 3.11 used to refuse."""
        self.plan("--check", "true")
        code, out, err = self.swarm("change", "t1", "--host", "pi", "-", stdin="use tabs")
        self.assertEqual(code, 0, out + err)
        self.assertTrue([m for m in self.board() if m["body"].strip() == "use tabs"])

    def test_a_mistyped_option_is_still_refused(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.swarm("status", "--nope")


class CheckTest(Sandbox):
    def found(self, **files):
        for name, text in files.items():
            path = self.repo / name.replace("__", "/")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return env.find_check(self.repo)

    def test_finds_the_projects_own_tests(self):
        self.assertIsNone(env.find_check(self.repo))
        self.assertEqual(self.found(**{"Makefile": "all:\n\techo\ntest:\n\techo\n"}), "make test")
        self.assertEqual(self.found(**{"go.mod": "module x"}), "go test ./...")
        self.assertEqual(self.found(**{"Cargo.toml": ""}), "cargo test")
        self.assertEqual(self.found(**{"package.json": '{"scripts": {"test": "vitest"}}'}), "npm test")
        self.assertEqual(self.found(**{"pnpm-lock.yaml": ""}), "pnpm test")

    def test_npm_placeholder_is_not_a_test(self):
        text = json.dumps({"scripts": {"test": 'echo "Error: no test specified" && exit 1'}})
        self.assertIsNone(self.found(**{"package.json": text}))

    def test_a_python_that_came_with_the_repository_is_not_run(self):
        """Looking for tests happens before anyone approves anything, so it must not run the repository's files."""
        ran = self.base / "ran"
        python = self.repo / ".venv/bin/python"
        python.parent.mkdir(parents=True)
        python.write_text(f"#!/bin/sh\necho x > '{ran}'\n")
        python.chmod(0o755)
        git(self.repo, "add", "-f", ".")
        self.assertRegex(self.found(**{"tests/test_a.py": ""}), "^python3 ")
        self.assertFalse(ran.exists())

    def test_the_plan_names_the_check_so_the_user_approves_it(self):
        (self.repo / "Makefile").write_text("test:\n\ttrue\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "make")
        self.assertIn("Check: make test", self.plan()[1])
        self.assertIn("Check: none", self.swarm("solve", "x", "--topic", "t2", "--no-check")[1])


class FirstRunTest(Sandbox):
    def test_doctor_is_green_and_changes_nothing(self):
        before = sorted(self.base.rglob("*"))
        code, out, _ = self.swarm("doctor")
        self.assertEqual(code, 0, out)
        self.assertIn("All set", out)
        self.assertEqual(sorted(self.base.rglob("*")), before)

    def test_doctor_live_names_the_agent_that_does_not_answer(self):
        with mock.patch.dict(os.environ, {"FAKE_DIE": "claude"}):
            code, out, _ = self.swarm("doctor", "--live")
        self.assertEqual(code, 1)
        self.assertRegex(out, r"fail +claude edits +claude-builder failed \(exit 3\): no quota")
        self.assertRegex(out, r"ok +agy answers")

    def test_doctor_live_tries_the_team_that_will_work_and_leaves_nothing_behind(self):
        before = sorted(self.base.rglob("*"))
        code, out, _ = self.swarm("doctor", "--live", "--team", "pi:small,pi:big,pi:small")
        self.assertEqual(code, 0, out)
        tried = sorted((c["args"][c["args"].index("--model") + 1], "write" in c["args"][-4]) for c in self.calls())
        self.assertEqual(tried, [("big", True), ("small", False)])
        self.assertFalse([c for c in self.calls() if Path(c["cwd"]).exists()])
        self.assertEqual([p for p in sorted(self.base.rglob("*")) if p != self.log], before)

    def test_doctor_live_finds_a_builder_that_may_not_edit_but_the_next_solve_still_starts(self):
        with mock.patch.dict(os.environ, {"FAKE_IDLE": "1"}):
            code, out, _ = self.swarm("doctor", "--live", "--team", "claude,pi,claude")
        self.assertEqual(code, 1)
        self.assertRegex(out, r"fail +pi edits +pi-builder answers, but did not create")
        self.assertEqual(self.plan("--team", "claude,pi,claude")[0], 0)

    def test_empty_status_says_how_to_start(self):
        self.assertIn("solve", self.swarm("status")[1])

    def test_demo_runs_to_a_plan_on_a_throwaway_project_and_shows_up_here(self):
        with mock.patch("tempfile.mkdtemp", return_value=str(self.base / "demo")):
            (self.base / "demo").mkdir()
            code, out, _ = self.swarm("demo", "--topic", "d1")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.status("d1")["label"], "plan ready")
        self.assertIn("d1", self.swarm("status")[1])
        shop = Path(self.state("d1")["repo"])
        self.assertFalse(shop.is_relative_to(self.repo))
        # The bug must be real, or the demo proves nothing.
        r = subprocess.run(["python3", "-m", "unittest", "discover", "-s", "tests"], cwd=shop, capture_output=True)
        self.assertNotEqual(r.returncode, 0)

    def test_board_stays_out_of_git_status_and_is_shared_by_subfolders_and_worktrees(self):
        (self.repo / "sub").mkdir()
        self.plan()
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        root = env.board_root(self.repo)
        self.assertEqual(env.board_root(self.repo / "sub"), root)
        self.assertEqual(env.board_root(self.tree), root)


class MessagesTest(Sandbox):
    def test_errors_say_what_to_do(self):
        (self.base / "plain").mkdir()
        cases = [
            (("solve",), "What would you like to solve"),
            (("approve",), "Nothing here is waiting for approval"),
            (("approve", "nope"), "no solve named 'nope'"),
            (("cancel",), "Nothing is running here"),
            (("solve", "x", "--cwd", str(self.base / "plain")), "not in a git repository"),
            (("solve", "x", "--topic", "../up"), "invalid topic"),
            (("solve", "x", "--omnigent"), "omnigent is not on PATH"),
        ]
        for args, text in cases:
            code, _, err = self.swarm(*args)
            self.assertEqual(code, 1, args)
            self.assertIn(text, err)
            self.assertNotIn("Traceback", err)
        self.assertFalse(list(env.state_dir().glob("*.json")))

    def test_missing_agent_is_named(self):
        (self.base / "bin/agy").unlink()
        self.assertIn("Not on PATH: agy", self.plan("--team", "claude,agy")[2])
        self.assertFalse(self.tree.exists())

    def test_two_plans_ask_which_one(self):
        self.plan()
        self.swarm("solve", "y", "--topic", "t2")
        self.assertIn("Which one?", self.swarm("approve")[2])

    def test_next_command_fits_the_place_the_user_is_in(self):
        self.assertEqual(flow.command_for("pi", "apply", "t"), "/swarm apply t")
        self.assertEqual(flow.command_for("agy", "apply", "t"), "/swarm-bridge:swarm")
        self.assertIn("swarm.py apply t", flow.command_for(None, "apply", "t"))

    def test_verdict_needs_the_word_at_the_start_of_a_line(self):
        self.assertEqual(flow.verdict("[banner]\n**PASS** ok", ("PASS", "CHANGES")), "PASS")

    def test_answers_lose_a_banner_line_and_worktree_links(self):
        self.assertEqual(flow.tidy_answer("[global instructions loaded]\n\nThe bug is in [shop.py](file:///tmp/w/shop.py)."),
                         "The bug is in shop.py.")
        # Brackets that start real content stay.
        self.assertEqual(flow.tidy_answer("[x] done\nmore"), "[x] done\nmore")
        self.assertEqual(flow.tidy_answer("**PASS**"), "**PASS**")
        self.assertIsNone(flow.verdict("It would PASS", ("PASS", "CHANGES")))

    def test_terminal_escapes_from_agents_are_dropped(self):
        self.assertEqual(flow.text_only("a\x1b]52;c;Zm9v\x07b\nc"), "a]52;c;Zm9vb\nc")

    def test_topic_names_come_from_the_problem(self):
        self.assertRegex(swarm.slug("The login page is slow!"), r"^login-page-slow-\d{4}-\d{6}$")
        self.assertRegex(swarm.slug("!!!"), r"^task-")


if __name__ == "__main__":
    unittest.main()
