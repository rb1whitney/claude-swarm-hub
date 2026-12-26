"""What a user can do next, decided once here and drawn by every plugin and the dashboard."""

import os
import time
import unittest
from unittest import mock

from fakes import Sandbox, comm, env, swarm


def state(phase, **more):
    now = time.time()
    return {"topic": "t1", "title": "x", "phase": phase, "step": "", "started": now, "updated": now - 3600,
            "team": [], "root": "/nowhere", "worktree": "/nowhere", **more}


def ids(info):
    return [(a["id"], a["enabled"]) for a in info]


class ActionTableTest(unittest.TestCase):
    def table(self, phase, running=False, **more):
        return swarm.actions(state(phase, **more), running)

    def test_each_phase_offers_what_fits(self):
        self.assertEqual(ids(self.table("discussing", running=True)), [("say", True), ("cancel", True)])
        self.assertEqual(ids(self.table("building", running=True)), [("say", True), ("cancel", True)])
        self.assertEqual(ids(self.table("planned", plan_id="004")),
                         [("approve", True), ("change", True), ("discard", True)])
        self.assertEqual(ids(self.table("done")),
                         [("apply", True), ("diff", True), ("change", True), ("discard", True)])
        self.assertEqual(self.table("applied"), [])
        self.assertEqual(self.table("discarded"), [])

    def test_a_stopped_build_can_go_again_only_with_a_plan(self):
        self.assertEqual(ids(self.table("failed", plan_id="004")), [("approve", True), ("discard", True)])
        self.assertEqual(ids(self.table("cancelled")), [("approve", False), ("discard", True)])
        self.assertEqual(self.table("cancelled")[0]["reason"], "there is no plan yet")
        # Interrupted: the phase says busy, but nobody holds the run.
        self.assertEqual(ids(self.table("building", plan_id="004")), [("approve", True), ("discard", True)])
        self.assertEqual(ids(self.table("revising", plan_id="004")), [("approve", False), ("discard", True)])

    def test_apply_is_the_main_choice_only_when_tests_and_review_passed(self):
        good = self.table("done", review="PASS", check_exit=0)
        bad = self.table("done", review="CHANGES", check_exit=0)
        self.assertTrue(good[0]["primary"])
        self.assertFalse(bad[0]["primary"])
        self.assertIn("review", bad[0]["note"])

    def test_only_reading_is_left_to_the_model(self):
        for phase in ("planned", "done", "failed"):
            for action in self.table(phase, running=phase == "discussing", plan_id="1"):
                self.assertEqual(action["user_only"], action["id"] != "diff", action)
        for action in swarm.START:
            self.assertTrue(action["user_only"])

    def test_every_action_has_one_key_and_text_ones_say_what_to_ask(self):
        for phase, running in (("discussing", True), ("asking", False), ("planned", False), ("done", False),
                               ("failed", False)):
            found = self.table(phase, running, plan_id="1", lesson={"who": "team", "text": "x"})
            self.assertEqual(len({a["key"] for a in found}), len(found))
            for a in found:
                self.assertEqual(bool(a.get("input")), a["id"] in ("say", "change", "answer"), a)
        self.assertEqual({a["id"]: a["key"] for a in swarm.START}, {"demo": "t", "solve": "n"})


class ContractTest(Sandbox):
    def test_status_json_carries_the_actions_the_brief_and_what_to_start(self):
        self.plan("--check", "true")
        found = self.swarm("status", "--json")[1]
        info = __import__("json").loads(found)
        self.assertEqual([a["id"] for a in info["start"]], ["demo", "solve"])
        run = info["runs"][0]
        self.assertEqual([a["id"] for a in run["actions"]], ["approve", "change", "discard"])
        self.assertEqual(run["brief"], "it is broken")

    def test_the_brief_is_kept_word_for_word_beside_the_thread(self):
        text = "  Fix it.\n\n- keep the name\n- no new deps  "
        self.swarm("solve", "--topic", "t1", "--check", "true", "-", stdin=text)
        self.assertEqual((env.board_root(self.repo) / "t1" / "brief.md").read_text(), text.strip() + "\n")
        self.assertEqual(comm.messages(env.board_root(self.repo) / "t1")[0]["type"], "brief")

    def test_text_status_names_every_next_step_for_the_place_the_user_is(self):
        self.plan("--check", "true")
        out = self.swarm("status", "--host", "agy")[1]
        self.assertIn("/swarm-bridge:swarm", out)


class BoardListTest(Sandbox):
    def test_board_json_lists_solves_and_plain_threads(self):
        self.plan("--check", "true")
        comm.post(env.board_root(self.repo), "chat", "claude", ["pi"], "brief", "plain talk")
        found = {t["topic"]: t for t in __import__("json").loads(self.swarm("board", "--json")[1])}
        self.assertEqual((found["t1"]["is_run"], found["chat"]["is_run"]), (True, False))
        self.assertEqual(found["chat"]["posts"], 1)
        self.assertEqual(found["t1"]["lead"], "agy-lead")


class ReviewChecklistTest(Sandbox):
    def test_the_reviewer_gets_the_request_word_for_word_and_its_checklist_is_kept(self):
        self.plan("--check", "true")
        self.swarm("approve")
        review = [c for c in self.calls() if "Review the diff" in c["prompt"]][0]["prompt"]
        self.assertIn("THE USER'S REQUEST, WORD FOR WORD", review)
        self.assertIn("it is broken", review.split("THE USER'S REQUEST, WORD FOR WORD")[1])
        self.assertEqual(self.state()["requirements"], [{"met": True, "text": '"it is broken" (new.txt:1)'}])
        # A reviewer that may not run anything marked "run the tests" as not met, which cost two needless builds.
        self.assertIn("do not list running it as a requirement", review)
        self.assertTrue(self.status()["ready"])

    def test_a_pass_with_an_unmet_requirement_is_not_a_pass(self):
        with mock.patch.dict(os.environ, {"FAKE_UNMET": "1"}):
            self.plan("--check", "true")
            self.swarm("approve")
        self.assertEqual(self.state()["review"], "CHANGES")
        self.assertFalse(self.status()["ready"])
        self.assertTrue([m for m in self.board() if "not met" in m["body"]])
