"""Read synthetic feed posts and resolve their fixed local controls."""

import json
import re

from .browser import _remaining, _TaskError

_POST_BUTTONS = {"Reply": ".reply", "Retweet": ".retweet", "Like": ".like"}
_POST_TOGGLES = {**_POST_BUTTONS, "Share": ".share"}
_POST_MENU = {
    "Share via DM": ".share",
    "Copy link to Tweet": ".copy",
    "Embed Tweet": ".embed",
    "Mute": ".menu-user",
    "Block": ".block-user",
    "Report": ".report",
}
_POST_CONTROLS = (*_POST_TOGGLES, "More", *_POST_MENU)


def _feed_controls(mode):
    if mode == "feed-menu":
        return (*_POST_BUTTONS, "More", *_POST_MENU)
    return tuple(_POST_TOGGLES)


def _read_feed(controls, deadline):
    _remaining(deadline)
    return controls.evaluate_all(
        """posts => posts.map(post => {
            const user = post.querySelector('.username').textContent.trim();
            const body = post.querySelector('.body').textContent.trim();
            const states = ['reply', 'retweet', 'like', 'share'].map(kind =>
                post.querySelector('.controls > .' + kind)?.classList.contains('active') ?? false);
            const menu = !!post.querySelector('.controls ul:not(.hide)');
            return JSON.stringify([user, body, states, menu]);
        })"""
    )


def _feed_post(encoded):
    row = json.loads(encoded)
    if (
        not isinstance(row, list)
        or len(row) != 4
        or not isinstance(row[0], str)
        or not row[0].startswith("@")
        or not isinstance(row[1], str)
        or not row[1]
        or not isinstance(row[2], list)
        or len(row[2]) != 4
        or any(type(flag) is not bool for flag in row[2])
        or type(row[3]) is not bool
    ):
        raise ValueError("Invalid MiniWoB feed post observation")
    return row


def _validate_feed_frame(mode, context):
    posts = [_feed_post(row) for row in context]
    if mode == "feed-menu" and (
        sum(row[3] for row in posts) > 1 or any(any(row[2]) for row in posts)
    ):
        raise ValueError("Invalid MiniWoB feed menu state")
    if mode == "feed-selection" and any(row[3] for row in posts):
        raise ValueError("MiniWoB selection feed does not expose menus")


def _feed_position(mode, context, action):
    index, control = action.number, action.value
    if index >= len(context) or control not in _feed_controls(mode):
        return None
    if control in _POST_MENU and not _feed_post(context[index])[3]:
        return None
    return (index,)


def _feed_control(page, spec, frame, action, deadline):
    controls = page.locator(spec.context)
    position = _feed_position(spec.context_mode, frame.context, action)
    if position is None:
        raise _TaskError("invalid_target")
    if tuple(_read_feed(controls, deadline)) != frame.context:
        raise _TaskError("changed_controls")
    target = controls.nth(position[0])
    if action.value == "More":
        return target.locator(".controls span.more")
    if action.value in _POST_MENU:
        return target.locator(f".controls ul:not(.hide) > li{_POST_MENU[action.value]}")
    return target.locator(f".controls > {_POST_TOGGLES[action.value]}")


def _feed_input(index, label):
    return {"type": "post-control", "post": index, "label": label}


def _feed_reference(task, goal, frame):
    posts = [_feed_post(item) for item in frame.context]
    if task == "social-media":
        match = re.fullmatch(r'For the user (@\S+), click on the "(.+)" button\.', goal)
        if not match or match[2] not in (*_POST_BUTTONS, *_POST_MENU):
            return None
        index = next((index for index, post in enumerate(posts) if post[0] == match[1]), None)
        if index is None:
            return None
        control = match[2] if match[2] in _POST_BUTTONS or posts[index][3] else "More"
        return _feed_input(index, control)
    match = re.fullmatch(
        r'Click the "(Reply|Retweet|Like|Share)" button on (all|[0-9]+) posts? by (@\S+) and then click Submit\.',
        goal,
    )
    if not match:
        return None
    control, count, user = match.groups()
    matches = [index for index, post in enumerate(posts) if post[0] == user]
    selected = set(matches if count == "all" else matches[: int(count)])
    for index, post in enumerate(posts):
        for label, active in zip(_POST_TOGGLES, post[2], strict=True):
            desired = index in selected and label == control
            if desired != active:
                return _feed_input(index, label)
    return {"type": "submit"}


def _verify_feed_transition(mode, frame, action, observed):
    if action.kind != "post-control":
        return False
    before = [_feed_post(item) for item in frame.context]
    after = [_feed_post(item) for item in observed.context]
    index = action.number
    if mode == "feed-menu" and action.value == "More":
        toggle = not before[index][3]
        for post in before:
            post[3] = False
        before[index][3] = toggle
        if observed.terminated:
            raise ValueError("MiniWoB feed ended while opening a menu")
    elif mode == "feed-selection":
        control = tuple(_POST_TOGGLES).index(action.value)
        before[index][2][control] = not before[index][2][control]
        if observed.terminated:
            raise ValueError("MiniWoB feed ended before submitting the selection")
    elif not observed.terminated:
        raise ValueError("MiniWoB single-post action did not terminate")
    if after != before:
        raise ValueError("MiniWoB feed did not record the requested post control")
    return True
