"""Summarize verified repeat observations on each declared browser case."""

from collections import Counter, defaultdict

from .model import json_text

_MAX_ARCHIVES = 32


def _reset_groups(observations, outcome_fields):
    groups = defaultdict(list)
    for reset_id, identity, outcome in observations:
        groups[reset_id].append((identity, outcome))
    result = []
    for reset, entries in sorted(groups.items(), key=lambda item: item[0] or ""):
        trajectories = Counter(identity for identity, _ in entries)
        outcomes = Counter(outcome for _, outcome in entries)
        result.append(
            {
                "reset_id": reset,
                "episodes": len(entries),
                "trajectories": [
                    {"episode_id": identity, "occurrences": count}
                    for identity, count in sorted(trajectories.items())
                ],
                "outcomes": [
                    {**dict(zip(outcome_fields, outcome, strict=True)), "occurrences": count}
                    for outcome, count in sorted(
                        outcomes.items(), key=lambda item: json_text(item[0])
                    )
                ],
            }
        )
    return result


def _case_summary(binding, observations, total, details, outcome_fields):
    recorded = len(observations)
    groups = _reset_groups(observations, outcome_fields)
    observed = [group for group in groups if group["reset_id"] is not None]
    repeated = any(group["episodes"] > 1 for group in observed)
    result = {
        **binding,
        "recorded_episodes": recorded,
        "missing_episodes": total - recorded,
        "unobserved_resets": sum(
            group["episodes"] for group in groups if group["reset_id"] is None
        ),
        "observed_reset_variants": len(observed),
        "repeated_observed_reset": repeated,
        "trajectory_variation_at_same_reset": any(
            len(group["trajectories"]) > 1 for group in observed
        ),
        "outcome_variation_at_same_reset": any(len(group["outcomes"]) > 1 for group in observed),
        "identical_recorded_episodes": (
            recorded == total
            and repeated
            and len(groups) == 1
            and len(groups[0]["trajectories"]) == 1
        ),
    }
    if details:
        result["resets"] = groups
    return result


def _coverage(rows):
    return {
        "planned_cases": len(rows),
        "recorded_episodes": sum(row["recorded_episodes"] for row in rows),
        "missing_episodes": sum(row["missing_episodes"] for row in rows),
        "cases_with_unobserved_resets": sum(row["unobserved_resets"] > 0 for row in rows),
        "cases_with_repeated_resets": sum(row["repeated_observed_reset"] for row in rows),
        "cases_with_reset_variation": sum(row["observed_reset_variants"] > 1 for row in rows),
        "cases_with_trajectory_variation_at_same_reset": sum(
            row["trajectory_variation_at_same_reset"] for row in rows
        ),
        "cases_with_outcome_variation_at_same_reset": sum(
            row["outcome_variation_at_same_reset"] for row in rows
        ),
        "cases_with_identical_episodes": sum(row["identical_recorded_episodes"] for row in rows),
    }
