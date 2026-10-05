"""Explain recorded official MiniWoB action selection from verified observations."""

from ._miniwob_tasks import TASKS
from .miniwob import (
    MiniWoBAction,
    MiniWoBSuite,
    _first_matching_rule,
    _Frame,
    replay_miniwob,
)
from .model import _label, fingerprint, json_text

_FORMAT = "webagentbench.miniwob-decision.v1"


def _rule_conditions(rule, frame, step):
    evaluated = []
    for condition in rule.when:
        matched = condition.matches(frame, step)
        evaluated.append({"condition": condition.to_dict(), "matched": matched})
        if not matched:
            break
    return evaluated


def _recorded_selection(case, before, step):
    policy = case.to_dict()["policy"]
    selection = {"policy_id": fingerprint(policy), "type": policy["type"]}
    if case.rules is not None:
        frame = _Frame.from_dict(before, TASKS[case.task])
        selected = _first_matching_rule(case.rules, frame, step)
        if selected is None:
            raise ValueError("MiniWoB recorded action has no matching rule")
        index, _ = selected
        selection["rule_index"] = index
        selection["evaluated_rules"] = [
            {
                "rule_index": position,
                "condition_count": len(rule.when),
                "evaluated_conditions": _rule_conditions(rule, frame, step),
                "matched": position == index,
            }
            for position, rule in enumerate(case.rules[: index + 1])
        ]
    elif case.actions is not None:
        selection["script_index"] = step
    else:
        selection["task_class"] = TASKS[case.task].class_name
    return selection


def explain_miniwob_decision(
    suite: MiniWoBSuite, trace: dict, case_id: str, step: int, *, allow_partial=False
) -> dict:
    """Explain how a recorded MiniWoB action was selected.

    Args:
        suite: Original planned suite.
        trace: Recorded observations and outcomes for the run.
        case_id: Recorded case whose policy decision is being reviewed.
        step: Zero-based index of the completed action.
        allow_partial: Accept a compatible trace from an unfinished suite.

    Returns:
        The verified action, policy selection, and observation identities.

    Raises:
        ValueError: The trace, case, or recorded action selection is invalid.
    """
    if not isinstance(suite, MiniWoBSuite):
        raise ValueError("MiniWoB decision review requires a planned suite")
    _label(case_id, "MiniWoB decision case ID")
    planned = MiniWoBSuite.from_dict(suite.to_dict())
    verified = replay_miniwob(planned, trace, case_id=case_id, allow_partial=allow_partial)
    episode = verified["episode"]
    steps = episode["steps"]
    if type(step) is not int or not 0 <= step < len(steps):
        raise ValueError("MiniWoB decision index must identify a recorded action")
    case = next(case for case in planned.cases if case.identifier == case_id)
    before = episode["initial"] if step == 0 else steps[step - 1]["after"]
    recorded = steps[step]
    after = recorded["after"]
    output = {
        "format": _FORMAT,
        "run_id": verified["source_run_id"],
        "planned_suite_id": planned.id,
        "case_id": case_id,
        "task": case.task,
        "seed": case.seed,
        "step": step,
        "action": MiniWoBAction.from_dict(recorded["action"]).to_dict(),
        "selection": _recorded_selection(case, before, step),
        "previous_observation_id": fingerprint(before),
        "observation_id": fingerprint(after),
        "raw_reward": after["raw_reward"],
        "terminated": after["terminated"],
        "allow_partial": allow_partial,
    }
    return {**output, "decision_id": fingerprint(output)}


def verify_miniwob_decision(suite: MiniWoBSuite, trace: dict, report: dict) -> dict:
    """Recompute a recorded decision explanation from its original run.

    Args:
        suite: Original planned suite.
        trace: Recorded source run.
        report: Saved decision explanation including the selected case and step.

    Returns:
        The verified decision, run, case, and step identifiers.

    Raises:
        ValueError: The explanation differs from the verified action and observations.
    """
    if (
        not isinstance(report, dict)
        or report.get("format") != _FORMAT
        or not {"case_id", "step"} <= report.keys()
        or type(report.get("allow_partial")) is not bool
    ):
        raise ValueError("Expected a MiniWoB decision explanation with the original selection")
    expected = explain_miniwob_decision(
        suite, trace, report["case_id"], report["step"], allow_partial=report["allow_partial"]
    )
    if json_text(report) != json_text(expected):
        raise ValueError("MiniWoB decision explanation differs from verified execution")
    return {field: expected[field] for field in ("decision_id", "run_id", "case_id", "step")}
