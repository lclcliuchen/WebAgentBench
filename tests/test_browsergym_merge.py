import unittest
from dataclasses import replace

from test_browsergym_study import _archive

from webagentbench import merge_browsergym_traces
from webagentbench.browsergym import _identity, _Images, _select_evidence, _verify_trace


def _fragments():
    _, trace = _archive()
    suite = trace.suite
    parts = tuple(_select_evidence(trace, replace(suite, cases=(case,))) for case in suite.cases)
    return trace, parts


def _changed(trace, *, reset=False, chromium=None):
    previous = trace.to_dict()
    if reset:
        previous["cases"][0]["reset"]["values"]["requested"] = 2
    if chromium is not None:
        previous["runtime"]["chromium"] = chromium
    images = _Images()
    for digest, body in trace._images:
        images.add(digest, body)
    report = _identity(
        trace.dataset, trace.plan, trace.suite, previous["runtime"], previous["cases"]
    )
    return _verify_trace(trace.dataset, trace.plan, trace.suite, report, images)


class BrowserGymMergeTests(unittest.TestCase):
    def test_merge_uses_sealed_order_independently_of_fragment_order_and_retries(self):
        trace, (first, second) = _fragments()
        assembled = merge_browsergym_traces(trace.suite, iter((second, first, second)))
        self.assertEqual(assembled, trace)
        with self.assertRaisesRegex(ValueError, "cover every planned case"):
            merge_browsergym_traces(trace.suite, [second])
        self.assertEqual(merge_browsergym_traces(trace.suite, [second], allow_partial=True), second)

    def test_rejects_conflicting_outcomes_runtime_and_case_contract(self):
        trace, (first, second) = _fragments()
        with self.assertRaisesRegex(ValueError, "conflict for case"):
            merge_browsergym_traces(trace.suite, [first, _changed(first, reset=True), second])
        with self.assertRaisesRegex(ValueError, "fixture plan, and runtime"):
            merge_browsergym_traces(trace.suite, [first, _changed(second, chromium="other-core")])
        altered = replace(trace.suite.cases[0], seed=trace.suite.cases[0].seed + 1)
        suite = replace(trace.suite, cases=(altered, trace.suite.cases[1]))
        with self.assertRaisesRegex(ValueError, "case order or contract"):
            merge_browsergym_traces(suite, [first, second])

    def test_rejects_a_valid_fragment_that_uses_the_wrong_full_suite_order(self):
        trace, _ = _fragments()
        reordered = _select_evidence(trace, replace(trace.suite, cases=trace.suite.cases[::-1]))
        with self.assertRaisesRegex(ValueError, "case order or contract"):
            merge_browsergym_traces(trace.suite, [reordered])
