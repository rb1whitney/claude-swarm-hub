"""Tests for multi-repo worktree support and cmd_wait failed-state handling."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agents  # noqa: E402
import comm  # noqa: E402
import env  # noqa: E402
import swarm  # noqa: E402


def _git(cwd, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed in {cwd}: {r.stderr}")
    return r.stdout


def _init_repo(path, filename, content):
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.name", "Test")
    _git(path, "config", "user.email", "test@example.com")
    (path / filename).write_text(content, encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-q", "-m", "initial")
    return path


class _MultiFakeBackend:
    """Fake backend that edits both repos during build and records extra_dirs."""

    def __init__(self):
        self.calls = []

    def check(self, team):
        return None

    def turn(self, member, prompt, cwd, write, seconds=None, extra_dirs=()):
        self.calls.append({"member": member["name"], "cwd": str(cwd), "write": write, "extra_dirs": tuple(extra_dirs)})
        if write:
            (Path(cwd) / "app.txt").write_text("updated-app\n", encoding="utf-8")
            for extra in extra_dirs:
                (Path(extra) / "lib.txt").write_text("updated-lib\n", encoding="utf-8")
            return "Updated app.txt and lib.txt"
        if member["role"] == "reviewer":
            return "PASS\nRequirements:\n- MET: \"update both\" (app.txt:1)"
        return "AGREE"


class CliAddDirTest(unittest.TestCase):
    def test_add_dir_passed_for_claude_codex_agy(self):
        for kind in ("claude", "codex", "agy"):
            cmd, _ = agents.CliBackend.command(
                {"name": f"{kind}-b", "kind": kind, "model": None, "role": "builder"},
                "hi",
                write=True,
                extra_dirs=("/tmp/extra-one", "/tmp/extra-two"),
            )
            self.assertEqual(cmd.count("--add-dir"), 2, f"{kind}: {cmd}")
            self.assertIn("/tmp/extra-one", cmd)
            self.assertIn("/tmp/extra-two", cmd)


class MultiRepoTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="swarm-multi-")
        self.base = Path(self._tmp.name)
        self.repo_a = _init_repo(self.base / "repo-a", "app.txt", "orig-app\n")
        self.repo_b = _init_repo(self.base / "repo-b", "lib.txt", "orig-lib\n")
        self.home = self.base / "home"
        self.home.mkdir()
        self._old_env = os.environ.get("HOME")
        os.environ["HOME"] = str(self.home)

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self._old_env
        self._tmp.cleanup()

    def _start_multi(self, topic="multi-test"):
        args = swarm.parser().parse_args([
            "solve",
            "--cwd", str(self.repo_a),
            "--repo", str(self.repo_a),
            "--repo", str(self.repo_b),
            "--team", "agy,claude,agy",
            "--topic", topic,
            "--no-check",
            "--background",
            "update both repos",
        ])
        tops = swarm._resolve_repos(Path(args.cwd), args.repo)
        backend = _MultiFakeBackend()
        with mock.patch.object(agents, "backend", return_value=backend):
            run = swarm.start("update both repos", tops[0], env.board_root(args.cwd), args, extra_tops=tops[1:])
        return run, backend

    def test_start_creates_shared_topic_worktrees_and_branches(self):
        run, _ = self._start_multi("shared-id")
        self.assertTrue(run.multi)
        self.assertEqual(len(run.repos), 2)
        wt_a = self.base / "repo-a-shared-id"
        wt_b = self.base / "repo-b-shared-id"
        self.assertTrue(wt_a.is_dir())
        self.assertTrue(wt_b.is_dir())
        self.assertEqual(_git(wt_a, "rev-parse", "--abbrev-ref", "HEAD").strip(), "solve/shared-id")
        self.assertEqual(_git(wt_b, "rev-parse", "--abbrev-ref", "HEAD").strip(), "solve/shared-id")
        swarm.cleanup(run)
        self.assertFalse(wt_a.exists())
        self.assertFalse(wt_b.exists())
        self.assertNotIn("solve/shared-id", _git(self.repo_a, "branch"))
        self.assertNotIn("solve/shared-id", _git(self.repo_b, "branch"))

    def test_build_diff_and_atomic_apply_conflict(self):
        run, backend = self._start_multi("build-conflict")
        run.build()
        self.assertEqual(run.s["phase"], "done")
        self.assertTrue(run.ready)
        self.assertEqual(backend.calls[0]["extra_dirs"], (str(self.base / "repo-b-build-conflict"),))
        self.assertIn("repo-a:app.txt", run.s["files"])
        self.assertIn("repo-b:lib.txt", run.s["files"])
        diff_text = run.diff()
        self.assertIn("=== repo-a ===", diff_text)
        self.assertIn("=== repo-b ===", diff_text)

        # Introduce a conflicting change in repo-b: apply MUST fail without modifying repo-a.
        (self.repo_b / "lib.txt").write_text("conflicting-lib\n", encoding="utf-8")
        args = swarm.parser().parse_args(["apply", "--cwd", str(self.repo_a), "build-conflict"])
        with self.assertRaises(comm.CommError) as ctx:
            swarm.cmd_apply(args)
        self.assertIn("nothing was changed in any repo", str(ctx.exception))
        self.assertEqual((self.repo_a / "app.txt").read_text(encoding="utf-8"), "orig-app\n")
        self.assertEqual(run.s["phase"], "done")
        swarm.cleanup(run)

    def test_build_and_apply_both_repos_then_cleanup(self):
        run, _ = self._start_multi("build-ok")
        run.build()
        args = swarm.parser().parse_args(["apply", "--cwd", str(self.repo_a), "build-ok"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = swarm.cmd_apply(args)
        self.assertEqual(rc, 0)
        self.assertEqual((self.repo_a / "app.txt").read_text(encoding="utf-8"), "updated-app\n")
        self.assertEqual((self.repo_b / "lib.txt").read_text(encoding="utf-8"), "updated-lib\n")
        self.assertIn("repo-a", out.getvalue())
        self.assertIn("repo-b", out.getvalue())
        self.assertFalse((self.base / "repo-a-build-ok").exists())
        self.assertFalse((self.base / "repo-b-build-ok").exists())

    def test_wait_on_failed_run_does_not_crash(self):
        run, _ = self._start_multi("wait-fail")
        run.save(phase="failed", error="simulated failure")
        args = swarm.parser().parse_args(["wait", "--cwd", str(self.repo_a), "wait-fail"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = swarm.cmd_wait(args)
        self.assertEqual(rc, 1)
        self.assertIn("simulated failure", out.getvalue())
        swarm.cleanup(run)


if __name__ == "__main__":
    unittest.main()
