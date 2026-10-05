"""Read and operate the rendered controls in the pinned synthetic inbox."""

import json
import re

from .browser import _remaining, _TaskError

_MESSAGE_CONTROLS = ("Back to inbox", "Delete", "Star", "Reply", "Forward")
_DRAFTS = ("Reply draft", "Forward draft")
_PERSON = r"[A-Z][A-Za-z'-]{1,30}"
_REQUEST_WORDS = {
    "Ask",
    "Can",
    "Could",
    "DEST",
    "Email",
    "Find",
    "Forward",
    "Get",
    "Give",
    "Go",
    "Hi",
    "I",
    "Locate",
    "Look",
    "Mail",
    "Message",
    "NAME",
    "Open",
    "Please",
    "Search",
    "Send",
    "Tell",
    "The",
    "Then",
    "To",
    "Use",
    "You",
    "Yesterday",
}


def _read_inbox_labels(controls, deadline):
    _remaining(deadline)
    return controls.evaluate_all(
        """nodes => {
            let position = 0;
            const names = {
                'close-email': 'Back to inbox', 'close-reply': 'Cancel draft',
                'close-forward': 'Cancel draft'
            };
            return nodes.map(node => {
                if (node.matches('.email-thread')) return 'Message ' + (++position);
                if (names[node.id]) return names[node.id];
                if (node.matches('.trash')) return 'Delete';
                if (node.matches('.star')) return 'Star';
                return node.innerText.trim();
            });
        }"""
    )


def _read_inbox(controls, deadline):
    snapshot = controls.evaluate(
        r"""area => {
            const inbox = area.querySelector('#main:not(.hide)');
            const message = area.querySelector('#email:not(.hide)');
            const reply = area.querySelector('#reply:not(.hide)');
            const forward = area.querySelector('#forward:not(.hide)');
            const text = (node, selector) => node.querySelector(selector).textContent.trim();
            const subject = (node, selector) => text(node, selector)
                .replace(/^subject:\s*(?:Re:\s*)?/i, '');
            if (inbox) {
                const summaries = Array.from(inbox.querySelectorAll('.email-thread'), thread => [
                    text(thread, '.email-sender'), text(thread, '.email-subject'),
                    text(thread, '.email-body')
                ]);
                return ['Inbox', ...summaries.map(row => JSON.stringify(row))];
            }
            if (message) return ['Message', text(message, '.email-sender'),
                text(message, '.email-subject'), text(message, '.email-body'),
                message.querySelector('.star.clicked') ? 'starred' : 'unstarred'];
            if (reply) return ['Reply draft', text(reply, '.reply-sender'),
                subject(reply, '.reply-subject')];
            if (forward) return ['Forward draft', subject(forward, '.forward-subject'),
                forward.querySelector('#forward-text').value];
            return null;
        }""",
        timeout=_remaining(deadline),
    )
    if snapshot is None:
        raise _TaskError("changed_controls")
    return snapshot


def _summaries(context):
    rows = []
    for item in context[1:]:
        entry = json.loads(item)
        if (
            not isinstance(entry, list)
            or len(entry) != 3
            or any(not isinstance(value, str) or not value.strip() for value in entry)
        ):
            raise ValueError("Invalid MiniWoB inbox summary")
        rows.append(tuple(entry))
    return rows


def _validate_inbox_frame(context, labels, value):
    view = context[0]
    if view == "Inbox":
        if value or labels != tuple(
            f"Message {index + 1}" for index in range(len(_summaries(context)))
        ):
            raise ValueError("MiniWoB inbox controls do not match their summaries")
    elif view == "Message":
        if (
            value
            or labels != _MESSAGE_CONTROLS
            or len(context) != 5
            or context[-1] not in ("starred", "unstarred")
        ):
            raise ValueError("Invalid MiniWoB message controls or star state")
    elif view in _DRAFTS:
        if labels != ("Cancel draft",) or len(context) != 3:
            raise ValueError("Invalid MiniWoB draft observation")
    else:
        raise ValueError("Invalid MiniWoB inbox view")


def _role_score(goal, name):
    pattern = rf"(?<![\w@]){re.escape(name)}(?![\w@])"
    sender = recipient = 0
    for candidate in re.finditer(pattern, goal):
        before = goal[: candidate.start()].lower()
        after = goal[candidate.end() :].lower()
        sender += 10 * bool(re.search(r"\b(?:from|by)\s+$", before))
        sender += 6 * bool(re.match(r"(?:['’]s\b|\s+(?:sent|emailed)\b)", after))
        sender += 3 * bool(re.match(r"\s+(?:e-?mail|message)\b", after))
        sender += 2 * bool(re.search(r"\b(?:message|mail|email)\s+$", before))
        recipient += 9 * bool(re.search(r"\bto\s+$", before))
        recipient += 5 * bool(re.search(r"\b(?:send|forward|give|pass)\s+$", before))
        recipient += 4 * bool(re.match(r"\s+(?:wants|needs|must|is waiting)\b", after))
    return sender, recipient


def _forward_names(goal, senders):
    mentioned = {
        sender for sender in senders if re.search(rf"(?<![\w@]){re.escape(sender)}(?![\w@])", goal)
    }
    if not mentioned:
        return None
    candidates = mentioned | {
        word.removesuffix("'s")
        for word in re.findall(_PERSON, goal)
        if word.removesuffix("'s") not in _REQUEST_WORDS
    }
    roles = {name: _role_score(goal, name) for name in candidates}
    alternatives = [
        (roles[by][0] + roles[to][1] - roles[by][1] - roles[to][0], by, to)
        for by in mentioned
        for to in candidates
        if by != to
        if roles[to][1] or to in mentioned
        if roles[by][0] or len(mentioned) == 1
    ]
    if not alternatives:
        return None
    alternatives.sort(reverse=True)
    winner = alternatives[0]
    if len(alternatives) > 1 and winner[0] == alternatives[1][0]:
        return None
    return winner[1], winner[2]


def _inbox_goal(goal, senders, forward_only):
    reply = re.search(r'"([^"\n]+)"', goal)
    direct = re.fullmatch(r"Find the email by (\S+) and (.+)", goal)
    if direct:
        sender, request = direct.groups()
        recipient = re.fullmatch(r"forward that email to (\S+)\.", request)
        if recipient:
            return "Forward", sender, recipient[1]
        if reply:
            return "Reply", sender, reply[1]
        if "trash icon" in request:
            return "Delete", sender, ""
        if "star icon" in request:
            return "Star", sender, ""
    elif reply and not forward_only:
        unquoted = goal[: reply.start()] + goal[reply.end() :]
        named = [
            name for name in senders if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", unquoted)
        ]
        if len(named) == 1:
            return "Reply", named[0], reply[1]
    if not forward_only:
        named = [name for name in senders if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", goal)]
        if len(named) == 1:
            if re.search(
                r"\b(?:delet\w*|trash\w*|remov\w*|discard\w*|eras\w*|destroy\w*|toss\w*|get rid|throw away)\b",
                goal,
                re.I,
            ):
                return "Delete", named[0], ""
            if re.search(
                r"\b(?:star|starred|starring|flag\w*|important|favou?rit\w*|bookmark\w*|asterisk)\b",
                goal,
                re.I,
            ):
                return "Star", named[0], ""
    names = _forward_names(goal, senders)
    return ("Forward", *names) if names else None


def _inbox_reference(task, goal, frame, initial):
    rows = _summaries(initial.context)
    target = _inbox_goal(goal, {row[0] for row in rows}, "forward-nl" in task)
    if target is None:
        return None
    operation, sender, answer = target
    view = frame.context[0]
    if view == "Inbox":
        choices = [index for index, message in enumerate(rows, 1) if message[0] == sender]
        return {"type": "click", "label": f"Message {choices[0]}"} if choices else None
    if view == "Message":
        return {"type": "click", "label": operation}
    if view == f"{operation} draft":
        return {"type": "submit"} if frame.value == answer else {"type": "fill", "text": answer}
    return None


def _abbreviated(text):
    return text if len(text) < 15 else text[:15] + ".."


def _verify_inbox_transition(frame, action, observed):
    before, after = frame.context, observed.context
    if action.kind == "submit":
        if not observed.terminated or after != before or frame.value != observed.value:
            raise ValueError("MiniWoB inbox did not record the submitted draft")
    if action.kind != "click":
        return False
    label = action.value
    if label.startswith("Message "):
        sender, subject, preview = _summaries(before)[int(label.removeprefix("Message ")) - 1]
        if (
            after[0] != "Message"
            or after[1] != sender
            or _abbreviated(after[2]) != subject
            or _abbreviated(after[3]) != preview
        ):
            raise ValueError("MiniWoB inbox opened a different message")
    elif label == "Star":
        if after[:-1] != before[:-1] or after[-1] == before[-1]:
            raise ValueError("MiniWoB inbox did not record the changed star state")
    elif label == "Reply":
        if after != ("Reply draft", before[1], before[2]) or observed.value:
            raise ValueError("MiniWoB inbox did not open the requested reply draft")
    elif label == "Forward":
        if after != ("Forward draft", before[2], before[3]) or observed.value:
            raise ValueError("MiniWoB inbox did not preserve the forwarded message")
    elif label == "Cancel draft":
        if after[0] != "Message" or after[2] != (
            before[2] if before[0] == "Reply draft" else before[1]
        ):
            raise ValueError("MiniWoB inbox did not return to the open message")
    elif label == "Back to inbox":
        if after[0] != "Inbox":
            raise ValueError("MiniWoB inbox did not restore the message list")
    elif after != before:
        raise ValueError("MiniWoB inbox changed an unrelated observation")
    return True
