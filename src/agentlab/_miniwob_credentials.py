"""Enter generated values in the pinned local credential fixtures."""

import re

from .browser import _remaining

_PASSWORD_LABELS = ("Password", "Verify password")
_LOGIN_LABELS = ("Username", "Password")


def _credential_input(label, text):
    pattern = r"[A-Za-z]{1,24}" if label == "Username" else r"[A-Za-z0-9]{2,6}"
    return re.fullmatch(pattern, text) is not None


def _credential_labels(controls, deadline):
    _remaining(deadline)
    return controls.evaluate_all(
        """nodes => nodes.map(node => {
            const fields = {username: 'Username', password: 'Password', verify: 'Verify password'};
            return fields[node.id] || node.innerText.trim();
        })"""
    )


def _credential_context(controls, deadline):
    return controls.evaluate(
        """area => {
            const popup = area.querySelector('#popup');
            const active = area.ownerDocument.activeElement?.id;
            const names = {username: 'Username', password: 'Password', verify: 'Verify password'};
            return [popup ? 'Dialog' : 'Form', names[active] || ''];
        }""",
        timeout=_remaining(deadline),
    )


def _validate_credential_frame(spec, context, labels, fields):
    stage, active = context
    names = tuple(spec.field_labels)
    if stage == "Dialog" and "click" in spec.actions:
        expected = (*names, "OK", "Cancel")
    elif stage == "Form":
        expected = names
    else:
        raise ValueError("Invalid MiniWoB credential fixture view")
    if labels != expected or active not in ("", *names) or len(fields) != len(expected):
        raise ValueError("Invalid MiniWoB credential controls")
    if any(not _credential_input(label, value) for label, value in zip(names, fields) if value):
        raise ValueError("Credential value is outside the MiniWoB fixture alphabet")


def _credential_position(frame, action):
    if frame.context[0] == "Dialog":
        if action.kind == "click" and action.value in ("OK", "Cancel"):
            return (frame.labels.index(action.value),)
        return None
    if action.kind == "submit":
        return ()
    if action.kind in ("focus", "fill-field") and action.value in frame.labels:
        return (frame.labels.index(action.value),)
    return None


def _credential_reference(task, goal, frame):
    if task == "enter-password":
        match = re.fullmatch(
            r'Enter the password "([A-Za-z0-9]{2,6})" into both text fields and press submit\.',
            goal,
        )
        if not match:
            return None
        required = zip(_PASSWORD_LABELS, (match[1], match[1]), strict=True)
    else:
        match = re.fullmatch(
            r'Enter the username "([A-Za-z]{1,24})" and the password "([A-Za-z0-9]{2,6})" into the text fields and press login\.',
            goal,
        )
        if not match:
            return None
        required = zip(_LOGIN_LABELS, match.groups(), strict=True)
    if frame.context[0] == "Dialog":
        return {"type": "click", "label": "Cancel"}
    for label, text in required:
        if frame.fields[frame.labels.index(label)] != text:
            if task == "login-user-popup" and frame.context[1] != label:
                return {"type": "focus", "label": label}
            return {"type": "fill-field", "label": label, "text": text}
    return {"type": "submit"}


def _verify_credential_transition(frame, action, observed):
    stage, active = observed.context
    if action.kind == "focus":
        if observed.terminated or (stage == "Form" and active != action.value):
            raise ValueError("MiniWoB did not focus the requested fixture field")
    elif action.kind == "click":
        if action.value == "Cancel" and (stage != "Form" or observed.terminated):
            raise ValueError("MiniWoB did not dismiss the fixture dialog")
        if action.value == "OK" and (stage != "Dialog" or not observed.terminated):
            raise ValueError("MiniWoB did not record the dialog exit")
    elif stage != "Form" or (action.kind == "submit" and not observed.terminated):
        raise ValueError("MiniWoB did not record the credential fixture result")
    if action.kind != "fill-field":
        previous = dict(zip(frame.labels, frame.fields, strict=True))
        current = dict(zip(observed.labels, observed.fields, strict=True))
        for label in (*_LOGIN_LABELS, "Verify password"):
            if previous.get(label) != current.get(label):
                raise ValueError("MiniWoB fixture changed a credential field without typing")
    return True
