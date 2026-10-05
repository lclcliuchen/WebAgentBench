import json
import os
import unittest
from pathlib import Path

from webagentbench import MiniWoBAction, MiniWoBSuite, replay_miniwob, run_miniwob
from webagentbench._miniwob_inbox import _inbox_goal
from webagentbench.miniwob import TASKS, _action_positions, _Frame, _verify_transition

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "miniwob" / "interaction-suite.json"


def _frame(task, labels=(), *, value=None, context, **changes):
    return _Frame.from_dict(
        {
            "labels": list(labels),
            "checked": [],
            "value": value,
            "context": context,
            "reward": 0.0,
            "raw_reward": 0.0,
            "terminated": False,
            **changes,
        },
        TASKS[task],
    )


def _post(user, *, liked=False, menu=False):
    return json.dumps([user, "Example post.", [False, False, liked, False], menu])


class MiniWoBInteractionTests(unittest.TestCase):
    def test_post_controls_require_the_visible_row_and_menu(self):
        task = "social-media"
        action = MiniWoBAction.from_dict({"type": "post-control", "post": 2, "label": "Mute"})
        self.assertEqual(action.to_dict(), {"type": "post-control", "post": 2, "label": "Mute"})
        for position in (-1, 12, True):
            with (
                self.subTest(position=position),
                self.assertRaisesRegex(ValueError, "post position"),
            ):
                MiniWoBAction.from_dict({"type": "post-control", "post": position, "label": "Mute"})
        posts = [_post(f"@user{i}") for i in range(5)]
        self.assertIsNone(_action_positions(_frame(task, context=posts), action, TASKS[task]))
        posts[2] = _post("@user2", menu=True)
        self.assertEqual(_action_positions(_frame(task, context=posts), action, TASKS[task]), (2,))

    def test_feed_replay_verifies_the_exact_toggled_post_and_control(self):
        task = "social-media-all"
        before = [_post(f"@user{i}") for i in range(5)]
        action = MiniWoBAction.from_dict({"type": "post-control", "post": 3, "label": "Like"})
        actual = before.copy()
        actual[3] = _post("@user3", liked=True)
        _verify_transition(
            task,
            TASKS[task],
            _frame(task, context=before),
            action,
            _frame(task, context=actual),
            (3,),
        )
        actual[1] = _post("@user1", liked=True)
        with self.assertRaisesRegex(ValueError, "requested post"):
            _verify_transition(
                task,
                TASKS[task],
                _frame(task, context=before),
                action,
                _frame(task, context=actual),
                (3,),
            )

    def test_inbox_replay_requires_the_visible_sender_and_forwarded_text(self):
        task = "email-inbox-forward"
        rows = [
            json.dumps(["Inez", "A topic", "Seeded text."]),
            json.dumps(["Tess", "Other", "Local text."]),
        ]
        initial = _frame(task, ("Message 1", "Message 2"), value="", context=["Inbox", *rows])
        labels = ("Back to inbox", "Delete", "Star", "Reply", "Forward")
        message = _frame(
            task,
            labels,
            value="",
            context=["Message", "Inez", "A topic", "Seeded text.", "unstarred"],
        )
        action = MiniWoBAction.from_dict({"type": "click", "label": "Message 1"})
        _verify_transition(task, TASKS[task], initial, action, message, (0,))
        unexpected = _frame(
            task,
            labels,
            value="",
            context=["Message", "Tess", "A topic", "Seeded text.", "unstarred"],
        )
        with self.assertRaisesRegex(ValueError, "different message"):
            _verify_transition(task, TASKS[task], initial, action, unexpected, (0,))
        draft = _frame(
            task,
            ("Cancel draft",),
            value="",
            context=["Forward draft", "A topic", "Replaced text."],
        )
        forward = MiniWoBAction.from_dict({"type": "click", "label": "Forward"})
        with self.assertRaisesRegex(ValueError, "preserve the forwarded message"):
            _verify_transition(task, TASKS[task], message, forward, draft, (4,))

    def test_inbox_paraphrases_use_named_roles_and_preserve_the_quoted_reply(self):
        senders = {"Ruthe", "Cherey", "Shannen"}
        cases = (
            ("Forward email to Ruthe from Cherey.", True, ("Forward", "Cherey", "Ruthe")),
            ("Please send Shannen Cherey's email.", True, ("Forward", "Cherey", "Shannen")),
            (
                'Respond "Vitae mattis dictum. Ut." to the email sent by Cherey.',
                False,
                ("Reply", "Cherey", "Vitae mattis dictum. Ut."),
            ),
            ("The message from Cherey needs to be deleted.", False, ("Delete", "Cherey", "")),
        )
        for prompt, forward_only, expected in cases:
            with self.subTest(prompt=prompt):
                self.assertEqual(_inbox_goal(prompt, senders, forward_only), expected)
        self.assertIsNone(_inbox_goal("Forward Ruthe and Cherey.", senders, True))

    def test_agreement_control_availability_follows_rendered_scroll_state(self):
        task = "sign-agreement"
        disabled = _frame(task, ("Cancel", "Agree"), value="", context=["0,1050", "disabled"])
        enabled = _frame(task, ("Cancel", "Agree"), value="", context=["1050,1050", "enabled"])
        agree = MiniWoBAction.from_dict({"type": "click", "label": "Agree"})
        self.assertIsNone(_action_positions(disabled, agree, TASKS[task]))
        self.assertEqual(_action_positions(enabled, agree, TASKS[task]), (1,))
        forged = _frame(task, ("Cancel", "Agree"), value="", context=["1050,1050", "disabled"])
        scroll = MiniWoBAction.from_dict({"type": "scroll-edge", "direction": "bottom"})
        with self.assertRaisesRegex(ValueError, "enable its controls"):
            _verify_transition(task, TASKS[task], disabled, scroll, forged, ())

    @unittest.skipUnless(
        os.environ.get("WEBAGENTBENCH_MINIWOB_ASSETS"), "pinned MiniWoB assets unavailable"
    )
    def test_interaction_example_matches_official_rewards_and_replays(self):
        suite = MiniWoBSuite.load(EXAMPLE)
        trace = run_miniwob(suite, Path(os.environ["WEBAGENTBENCH_MINIWOB_ASSETS"]))
        self.assertEqual(replay_miniwob(suite, trace)["episodes"], 21)
        episodes = {episode["id"]: episode for episode in trace["episodes"]}
        self.assertEqual(episodes.pop("inbox-wrong-text")["raw_reward"], -1.0)
        self.assertEqual(episodes.pop("feed-wrong-control")["raw_reward"], -1.0)
        self.assertAlmostEqual(episodes.pop("directory-partial")["raw_reward"], 0.4)
        self.assertEqual(episodes.pop("inbox-budget")["reason"], "step_limit")
        for identifier, episode in episodes.items():
            with self.subTest(case=identifier):
                self.assertEqual(episode["reason"], "terminated")
                self.assertEqual(episode["raw_reward"], 1.0)
        self.assertEqual(
            episodes["inbox-forward"]["steps"][1]["after"]["context"][0], "Forward draft"
        )
        self.assertEqual(episodes["directory"]["steps"][-1]["after"]["context"][0], "5")
