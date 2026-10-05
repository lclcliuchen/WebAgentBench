import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from webagentbench import (
    BenchmarkDataset,
    BrowserOutcome,
    BrowserPlan,
    BrowserRun,
    BrowserRunStore,
    EpisodeStep,
    EpisodeTask,
    EpisodeTrace,
    evaluate_predictions,
    replay_browser_trace,
    run_browser_benchmark,
)
from webagentbench.model import fingerprint

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "browser" / "episodes"
FIXED = EXAMPLE.parent


def _manifest():
    return json.loads((EXAMPLE / "plan.json").read_text(encoding="utf-8"))


def _load(manifest):
    return BrowserPlan._from_manifest(manifest, lambda name: (EXAMPLE / name).read_bytes())


def _rehash(trace):
    trace["run_id"] = fingerprint(
        {field: value for field, value in trace.items() if field != "run_id"}
    )


def _command(*args):
    return subprocess.run(
        [sys.executable, "-m", "webagentbench", "benchmark", *map(str, args)],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout


class EpisodePolicyTests(unittest.TestCase):
    def setUp(self):
        self.plan = BrowserPlan.load(EXAMPLE / "plan.json")
        self.dataset = BenchmarkDataset.load(EXAMPLE / "dataset.json")

    def test_policy_copies_typed_observation_and_checks_success_before_budget(self):
        task = self.plan.tasks[0]
        self.assertIsInstance(task, EpisodeTask)
        state = task.policy.initial_state
        frame = (("receipt", None), ("reference", "REC-999"), ("state", "waiting"))
        decision, reason, value = task._evaluate(state, frame, 0)
        self.assertIsNone(reason)
        self.assertIsNone(value)
        self.assertEqual(
            decision.action.to_dict(),
            {"type": "fill", "target": "entry", "value": "REC-999"},
        )
        self.assertEqual(decision.next_state, "submit")
        final = (
            ("receipt", "REC-999"),
            ("reference", "REC-999"),
            ("state", "approved"),
        )
        self.assertEqual(
            task._evaluate("done", final, task.max_steps), (None, "success", "REC-999")
        )

    def test_terminal_failure_precedes_success_when_both_match(self):
        data = _manifest()["tasks"][0]
        data["failure"] = copy.deepcopy(data["success"])
        task = EpisodeTask.from_dict(data)
        frame = (
            ("receipt", "REC-304"),
            ("reference", "REC-304"),
            ("state", "approved"),
        )
        self.assertEqual(task._evaluate("done", frame, 2), (None, "terminal_failure", None))

    def test_first_matching_rule_and_optional_action_source(self):
        data = _manifest()["tasks"][0]
        data["observations"][1]["optional"] = True
        data["policy"]["states"][0]["rules"].append(
            {
                "when": [],
                "action": {"type": "fill", "target": "entry", "value": "fallback"},
                "next_state": "submit",
            }
        )
        task = EpisodeTask.from_dict(data)
        missing = (("receipt", None), ("reference", None), ("state", "waiting"))
        self.assertEqual(task._evaluate("enter", missing, 0), (None, "missing_action_value", None))
        fallback = (("receipt", None), ("reference", None), ("state", "draft"))
        decision, reason, _ = task._evaluate("enter", fallback, 0)
        self.assertIsNone(reason)
        self.assertEqual(decision.rule, 1)
        self.assertEqual(decision.action.value, "fallback")

    def test_rejects_invalid_policy_symbols_and_types(self):
        allowed = _manifest()["tasks"][1]
        for label, operation in (
            (
                "undeclared state",
                lambda task: task["policy"]["states"][0]["rules"][0].update(next_state="missing"),
            ),
            ("wrong value type", lambda task: task["success"][0].update(value="3")),
            ("numeric contains", lambda task: task["success"][0].update(op="contains")),
            (
                "script action",
                lambda task: task["policy"]["states"][0]["rules"][0]["action"].update(
                    type="script"
                ),
            ),
            ("oversized budget", lambda task: task.update(max_steps=33)),
            (
                "duplicate observation",
                lambda task: task["observations"].append(task["observations"][0]),
            ),
        ):
            with self.subTest(label=label):
                copied = copy.deepcopy(allowed)
                operation(copied)
                with self.assertRaises(ValueError):
                    EpisodeTask.from_dict(copied)

    def test_canonical_identity_normalizes_task_states_and_named_observations(self):
        manifest = _manifest()
        manifest["tasks"].reverse()
        manifest["fixtures"].reverse()
        for task in manifest["tasks"]:
            task["observations"].reverse()
            task["policy"]["states"].reverse()
        alternate = _load(manifest)
        self.assertEqual(alternate.id, self.plan.id)
        self.assertEqual(alternate.to_dict(), self.plan.to_dict())
        fixed = BrowserPlan.load(FIXED / "plan.json")
        self.assertEqual(fixed.schema_version, 1)
        self.assertEqual(
            fixed.id, "43556d32fd7303cd9a50da68e1447bfc5bf7929e9b0ba365153232e5a3f5c2ad"
        )

    def _saved_trace(self):
        sample_frames = {
            "copy-reference": [
                (
                    "pages/form.html",
                    {"receipt": None, "reference": "REC-304", "state": "waiting"},
                ),
                (
                    "pages/form.html",
                    {"receipt": None, "reference": "REC-304", "state": "waiting"},
                ),
                (
                    "pages/form.html",
                    {"receipt": "REC-304", "reference": "REC-304", "state": "approved"},
                ),
            ],
            "count-items": [("pages/counter.html", {"count": count}) for count in range(4)],
            "navigate-catalog": [
                ("pages/catalog.html", {"item": None, "state": "catalog"}),
                ("pages/item.html", {"item": "Field notebook", "state": "item"}),
            ],
        }
        outcomes = []
        for task in self.plan.tasks:
            state = task.policy.initial_state
            steps = []
            for index, (page, values) in enumerate(sample_frames[task.case_id]):
                frame = tuple(sorted(values.items()))
                decision, reason, result = task._evaluate(state, frame, index)
                steps.append(EpisodeStep(page, state, frame, decision))
                if decision is not None:
                    state = decision.next_state
            outcomes.append(
                BrowserOutcome(
                    task.case_id,
                    result,
                    len(steps) - 1,
                    steps[-1].page,
                    episode=EpisodeTrace(reason, tuple(steps)),
                )
            )
        return BrowserRun(
            self.dataset.id, self.plan.id, "160.0.1.1", 10_000, tuple(outcomes), 2
        ).to_dict()

    def test_offline_replay_checks_transition_even_when_trace_hash_is_recomputed(self):
        trace = self._saved_trace()
        report = replay_browser_trace(self.dataset, self.plan, trace)
        self.assertEqual((report["cases"], report["steps"], report["reward"]), (3, 9, 3))
        first = trace["outcomes"][0]["episode"]["steps"][0]
        first["decision"]["action"]["value"] = "forged"
        _rehash(trace)
        with self.assertRaisesRegex(ValueError, "policy decision differs"):
            replay_browser_trace(self.dataset, self.plan, trace)

    def test_offline_replay_validates_redundant_terminal_flags_and_predictions(self):
        trace = self._saved_trace()
        broken_flags = copy.deepcopy(trace)
        broken_flags["outcomes"][0]["episode"]["reward"] = 0
        _rehash(broken_flags)
        with self.assertRaisesRegex(ValueError, "terminal flags or reward"):
            replay_browser_trace(self.dataset, self.plan, broken_flags)
        trace["predictions"]["predictions"][0]["value"] = "same plan, wrong answer"
        _rehash(trace)
        with self.assertRaisesRegex(ValueError, "predictions or checksums"):
            replay_browser_trace(self.dataset, self.plan, trace)

    def test_policy_trace_rejects_mistyped_frame_or_nonfixture_page(self):
        trace = self._saved_trace()
        wrong_type = copy.deepcopy(trace)
        wrong_type["outcomes"][1]["episode"]["steps"][0]["observations"]["count"] = "0"
        _rehash(wrong_type)
        with self.assertRaisesRegex(ValueError, "finite number"):
            replay_browser_trace(self.dataset, self.plan, wrong_type)
        trace["outcomes"][0]["episode"]["steps"][0]["page"] = "unknown.html"
        _rehash(trace)
        with self.assertRaisesRegex(ValueError, "step state or fixture"):
            replay_browser_trace(self.dataset, self.plan, trace)

    def test_runtime_trace_reason_must_match_the_failed_stage(self):
        trace = self._saved_trace()
        row = trace["outcomes"][0]
        step = row["episode"]["steps"][0]
        row.update(
            completed_actions=0,
            value=None,
            status="abstained",
            stage="action",
            error="invalid_number",
            episode={
                "reason": "invalid_number",
                "steps": [step],
                "terminated": False,
                "truncated": True,
                "reward": 0,
            },
        )
        _rehash(trace)
        with self.assertRaisesRegex(ValueError, "terminal result"):
            replay_browser_trace(self.dataset, self.plan, trace)


@unittest.skipUnless(
    os.environ.get("WEBAGENTBENCH_TEST_BROWSER") == "1",
    "Chromium integration tests are opt-in",
)
class ChromiumEpisodeTests(unittest.TestCase):
    def setUp(self):
        self.plan = BrowserPlan.load(EXAMPLE / "plan.json")
        self.dataset = BenchmarkDataset.load(EXAMPLE / "dataset.json")

    def test_real_form_counter_and_navigation_episodes_replay_exactly(self):
        run = run_browser_benchmark(self.dataset, self.plan)
        self.assertEqual(run.schema_version, 2)
        self.assertEqual([row.completed_actions for row in run.outcomes], [2, 3, 1])
        self.assertEqual([row.episode.reason for row in run.outcomes], ["success"] * 3)
        self.assertEqual([row.value for row in run.outcomes], ["REC-304", 3, "Field notebook"])
        self.assertEqual(
            [step.page for step in run.outcomes[2].episode.steps],
            ["pages/catalog.html", "pages/item.html"],
        )
        self.assertEqual(
            evaluate_predictions(self.dataset, run.predictions, require_complete=True)["metrics"][
                "passed"
            ],
            3,
        )
        with tempfile.TemporaryDirectory() as tmp:
            trace_path = Path(tmp) / "trace.json"
            trace_path.write_text(json.dumps(run.to_dict()), encoding="utf-8")
            report = json.loads(
                _command(
                    "browser-replay",
                    EXAMPLE / "dataset.json",
                    EXAMPLE / "plan.json",
                    trace_path,
                    "--rerun",
                )
            )
        self.assertTrue(report["rerun"])
        self.assertEqual((report["steps"], report["reward"]), (9, 3))

    def test_real_terminal_failure_budget_truncation_and_action_timeout(self):
        manifest = _manifest()
        manifest["tasks"][0]["policy"]["states"][0]["rules"][0]["action"] = {
            "type": "fill",
            "target": "entry",
            "value": "wrong",
        }
        manifest["tasks"][1]["max_steps"] = 2
        manifest["tasks"][2]["policy"]["states"][0]["rules"][0]["action"]["target"] = "missing"
        plan = _load(manifest)
        run = run_browser_benchmark(self.dataset, plan, timeout_ms=1500)
        self.assertEqual(
            [row.episode.reason for row in run.outcomes],
            ["terminal_failure", "step_limit", "timeout"],
        )
        self.assertEqual([row.episode.terminated for row in run.outcomes], [True, False, False])
        self.assertEqual([row.episode.truncated for row in run.outcomes], [False, True, True])
        self.assertEqual([row.episode.reward for row in run.outcomes], [0, 0, 0])
        self.assertEqual([row.completed_actions for row in run.outcomes], [2, 2, 0])
        self.assertEqual([row.stage for row in run.outcomes], ["policy", "policy", "action"])
        self.assertEqual([len(row.episode.steps) for row in run.outcomes], [3, 3, 1])
        self.assertEqual(replay_browser_trace(self.dataset, plan, run.to_dict())["reward"], 0)

    def test_durable_resume_preserves_episode_frames_and_scores(self):
        trace = run_browser_benchmark(self.dataset, self.plan).to_dict()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "episodes.sqlite"
            with BrowserRunStore(path, create=True) as store:
                self.assertTrue(store.initialize(self.dataset, self.plan))
                self.assertEqual(store.run(limit=1)["completed"], 1)
            with BrowserRunStore(path) as store:
                self.assertEqual(store.status()["pending"], 2)
                self.assertEqual(store.run()["completed"], 2)
            with BrowserRunStore(path, readonly=True) as store:
                self.assertEqual(store.verify()["outcomes"], 3)
                self.assertEqual(store.export().to_dict(), trace)
                self.assertEqual(store.score(require_complete=True)["metrics"]["passed"], 3)
