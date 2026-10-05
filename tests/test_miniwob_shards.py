import copy
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from webagentbench import (
    MiniWoBSuite,
    merge_miniwob_traces,
    partition_miniwob_suite,
    replay_miniwob,
)
from webagentbench.cli import main
from webagentbench.miniwob import _FIXED_DEPENDENCIES, _episode_summary, _report
from webagentbench.model import json_text

RUNTIME = {**_FIXED_DEPENDENCIES, "numpy": "2.5.5", "chromium": "160.0.8195.19"}


def _suite():
    return MiniWoBSuite.from_dict(
        {
            "schema_version": 1,
            "name": "official-inputs",
            "cases": [
                {
                    "id": identifier,
                    "task": task,
                    "seed": seed,
                    "max_actions": 1,
                    "timeout_ms": 5000,
                    "policy": {"type": "script", "actions": [{"type": "click", "label": "A"}]},
                }
                for identifier, task, seed in (
                    ("gamma", "click-link", 42),
                    ("alpha", "click-button", 73),
                    ("beta", "click-button", 42),
                )
            ],
        }
    )


def _trace(suite, *, outcomes=None, runtime=RUNTIME):
    records = []
    for case in suite.cases:
        raw = (outcomes or {}).get(case.identifier, 1.0)
        goal = "Click the named control."
        initial = {
            "labels": ["A", "B"],
            "checked": [],
            "value": None,
            "reward": 0.0,
            "raw_reward": 0.0,
            "terminated": False,
        }
        if raw is None:
            records.append(_episode_summary(case, goal, initial, [], "timeout"))
            continue
        after = dict(initial, reward=float(raw > 0), raw_reward=raw, terminated=True)
        step = {"action": {"type": "click", "label": "A"}, "after": after}
        records.append(_episode_summary(case, goal, initial, [step], "terminated"))
    return _report(suite, runtime, records)


class MiniWoBShardTests(unittest.TestCase):
    def test_partial_merge_retains_canonical_scope_across_overlapping_fragments(self):
        suite = _suite()
        outcomes = {"alpha": -1.0, "gamma": None}
        fragments = [
            _trace(partition_miniwob_suite(suite, (index, 3)), outcomes=outcomes)
            for index in range(3)
        ]
        early = (fragments[2], fragments[0], fragments[2])
        with self.assertRaisesRegex(ValueError, "missing planned cases: beta"):
            merge_miniwob_traces(suite, early)
        partial = merge_miniwob_traces(suite, early, allow_partial=True)
        expected = _trace(partition_miniwob_suite(suite, (0, 2)), outcomes=outcomes)
        self.assertEqual(json_text(partial), json_text(expected))
        receipt = replay_miniwob(suite, partial, allow_partial=True)
        self.assertEqual((receipt["recorded_episodes"], receipt["planned_episodes"]), (2, 3))
        self.assertEqual(
            merge_miniwob_traces(suite, (partial, fragments[1])), _trace(suite, outcomes=outcomes)
        )
        with self.assertRaisesRegex(ValueError, "nonempty list"):
            merge_miniwob_traces(suite, (), allow_partial=True)

    def test_shards_keep_canonical_order_case_contracts_and_required_assets(self):
        suite = _suite()
        even = partition_miniwob_suite(suite, (0, 2))
        odd = partition_miniwob_suite(suite, (1, 2))
        self.assertEqual(even.cases, suite.cases[::2])
        self.assertEqual(odd.cases, suite.cases[1::2])
        self.assertEqual(even.name, odd.name)
        self.assertEqual(even.assets, suite.assets)
        self.assertNotIn("miniwob/click-link.html", odd.assets)
        self.assertEqual(partition_miniwob_suite(suite, (0, 1)).id, suite.id)
        for shard in ((0, 4), (3, 3), (-1, 2), (False, 1)):
            with self.subTest(shard=shard), self.assertRaises(ValueError):
                partition_miniwob_suite(suite, shard)

    def test_merge_reconstructs_serial_record_and_retains_negative_and_cutoff(self):
        suite = _suite()
        outcomes = {"beta": -1.0, "gamma": None}
        parts = [
            _trace(partition_miniwob_suite(suite, (index, 2)), outcomes=outcomes)
            for index in range(2)
        ]
        merged = merge_miniwob_traces(suite, (parts[1], parts[0], parts[1]))
        self.assertEqual(json_text(merged), json_text(_trace(suite, outcomes=outcomes)))
        self.assertEqual(replay_miniwob(suite, merged)["successes"], 1)
        self.assertEqual(merged["tasks"]["click-link"]["truncated"], 1)
        self.assertEqual(merged["episodes"][1]["raw_reward"], -1.0)
        with self.assertRaisesRegex(ValueError, "missing planned cases: beta"):
            merge_miniwob_traces(suite, parts[:1])

    def test_verified_duplicate_must_have_identical_outcome_and_runtime(self):
        suite = _suite()
        first = partition_miniwob_suite(suite, (0, 2))
        second = partition_miniwob_suite(suite, (1, 2))
        with self.assertRaisesRegex(ValueError, "conflict for case 'alpha'"):
            merge_miniwob_traces(suite, (_trace(suite), _trace(first, outcomes={"alpha": -1})))
        bumped = _trace(second, runtime={**RUNTIME, "chromium": "161.0"})
        with self.assertRaisesRegex(ValueError, "share the recorded runtime"):
            merge_miniwob_traces(suite, (_trace(first), bumped))

    def test_forged_metadata_reordering_and_unplanned_cases_are_rejected(self):
        suite = _suite()
        subset = partition_miniwob_suite(suite, (0, 2))
        changed = subset.to_dict()
        changed["cases"][0]["seed"] = 1729
        wrong_seed = _trace(MiniWoBSuite.from_dict(changed))
        with self.assertRaises(ValueError):
            merge_miniwob_traces(suite, (wrong_seed,))
        original = _trace(subset)
        for change in ("assets", "metrics", "order", "duplicate", "unknown"):
            altered = copy.deepcopy(original)
            if change == "assets":
                altered["assets"].pop("miniwob/click-link.html")
            elif change == "metrics":
                altered["metrics"]["successes"] = 0
            elif change == "order":
                altered["episodes"].reverse()
            elif change == "duplicate":
                altered["episodes"][1]["id"] = "alpha"
            else:
                altered["episodes"][1]["id"] = "other"
            with self.subTest(change=change), self.assertRaises(ValueError):
                merge_miniwob_traces(suite, (_trace(suite), altered))


class MiniWoBShardCliTests(unittest.TestCase):
    def test_cli_emits_a_partial_merge_with_its_planned_suite_count(self):
        suite = _suite()
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            manifest, target = root / "suite.json", root / "merged.json"
            manifest.write_text(json_text(suite.to_dict()), encoding="ascii")
            fragments = []
            for index in (2, 0):
                fragment = root / f"fragment-{index}.json"
                subset = partition_miniwob_suite(suite, (index, 3))
                fragment.write_text(json_text(_trace(subset)), encoding="ascii")
                fragments.append(str(fragment))
            with redirect_stdout(StringIO()) as output:
                main(
                    [
                        "benchmark",
                        "miniwob-merge",
                        str(manifest),
                        str(target),
                        *fragments,
                        "--allow-partial",
                    ]
                )
            receipt = json.loads(output.getvalue())
            verified = replay_miniwob(suite, json.loads(target.read_bytes()), allow_partial=True)
            self.assertEqual(
                receipt,
                {
                    key: verified[key]
                    for key in ("run_id", "episodes", "planned_suite_id", "planned_episodes")
                },
            )
            self.assertEqual((receipt["episodes"], receipt["planned_episodes"]), (2, 3))

    def test_cli_merges_and_replays_without_assets(self):
        suite = _suite()
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            manifest, target = root / "suite.json", root / "merged.json"
            manifest.write_text(json_text(suite.to_dict()), encoding="ascii")
            fragments = []
            for index in range(2):
                with redirect_stdout(StringIO()) as stream:
                    main(["benchmark", "miniwob-shard", str(manifest), f"{index}/2"])
                subset = MiniWoBSuite.from_dict(json.loads(stream.getvalue()))
                path = root / f"part-{index}.json"
                path.write_text(json_text(_trace(subset)), encoding="ascii")
                fragments.append(str(path))
            with redirect_stdout(StringIO()) as stream:
                main(["benchmark", "miniwob-merge", str(manifest), str(target), *fragments[::-1]])
            expected = _trace(suite)
            self.assertEqual(target.read_text(encoding="ascii"), json_text(expected) + "\n")
            self.assertEqual(json.loads(stream.getvalue())["run_id"], expected["run_id"])
            with redirect_stdout(StringIO()) as stream:
                main(["benchmark", "miniwob-replay", str(manifest), str(target)])
            self.assertEqual(json.loads(stream.getvalue())["episodes"], 3)

    def test_failed_merge_preserves_existing_output_and_input_files(self):
        suite = _suite()
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            manifest, target, fragment = (root / name for name in ("suite", "target", "fragment"))
            manifest.write_text(json_text(suite.to_dict()), encoding="ascii")
            part = json_text(_trace(partition_miniwob_suite(suite, (0, 2))))
            fragment.write_text(part, encoding="ascii")
            target.write_text("previous result", encoding="ascii")
            for output, expected in ((target, "missing planned cases"), (fragment, "its inputs")):
                argv = ["benchmark", "miniwob-merge", str(manifest), str(output), str(fragment)]
                with redirect_stderr(StringIO()) as stream, self.assertRaises(SystemExit) as error:
                    main(argv)
                self.assertEqual(error.exception.code, 2)
                self.assertIn(expected, stream.getvalue())
            self.assertEqual(target.read_text(encoding="ascii"), "previous result")
            self.assertEqual(fragment.read_text(encoding="ascii"), part)
