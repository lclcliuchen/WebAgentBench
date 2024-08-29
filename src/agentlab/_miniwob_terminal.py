"""Use browser keyboard input with the pinned terminal widget's generated file list."""

import re

from .browser import _remaining, _TaskError

_MOCK_FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}(?:\.[A-Za-z0-9]{1,8}){0,2}")


def _validate_mock_file(name):
    if not isinstance(name, str) or _MOCK_FILE.fullmatch(name) is None:
        raise ValueError("MiniWoB expects a basename from the terminal fixture's file list")
    return name


def _terminal_context(controls, deadline):
    rows = controls.evaluate(
        """panel => [...panel.querySelectorAll('.terminal-line, .terminal-output')].map(node => {
            if (node.querySelector('#active-input')) return null;
            if (node.classList.contains('terminal-line')) return ['command', node.querySelector('.command').textContent];
            return ['output', node.querySelector('.output').textContent];
        }).filter(Boolean)""",
        timeout=_remaining(deadline),
    )
    files = []
    for index, (kind, text) in enumerate(rows):
        if kind == "command" and text == "ls" and index + 1 < len(rows):
            files = rows[index + 1][1].split()
    if len(rows) >= 2 and rows[-2][0] == "command" and rows[-2][1].startswith("rm "):
        return ["Removal", rows[-2][1].removeprefix("rm "), *files]
    return ["Files", *files] if files else ["Ready"]


def _validate_terminal_frame(context):
    state, *data = context
    if state == "Ready" and not data:
        return
    if state == "Removal" and data:
        if data[0] not in data[1:]:
            raise ValueError("MiniWoB terminal fixture did not list the removed entry")
        data = data[1:]
    elif state != "Files":
        raise ValueError("Invalid MiniWoB terminal fixture view")
    if not 3 <= len(data) <= 5 or sorted(set(data)) != data:
        raise ValueError("Invalid MiniWoB terminal fixture file listing")
    for name in data:
        _validate_mock_file(name)


def _terminal_position(frame, action):
    if action.kind == "list-mock-files" and frame.context[0] in ("Ready", "Files"):
        return ()
    if (
        action.kind == "remove-mock-file"
        and frame.context[0] == "Files"
        and action.value in frame.context[1:]
    ):
        return ()
    return None


def _terminal_reference(goal, frame):
    if frame.context[0] == "Ready":
        return {"type": "list-mock-files"}
    match = re.fullmatch(
        r"Use the terminal below to delete a file (?:ending with the extension (\.[A-Za-z.]+)|that has no file extension)\.?",
        goal,
    )
    if not match:
        return None
    candidates = frame.context[1:]
    if match[1]:
        name = next((name for name in candidates if name.endswith(match[1])), None)
    else:
        name = next((name for name in candidates if "." not in name), None)
    return {"type": "remove-mock-file", "name": name} if name else None


def _apply_terminal_input(page, action, frame, deadline):
    if _terminal_position(frame, action) is None:
        raise _TaskError("invalid_target")
    command = (
        "ls" if action.kind == "list-mock-files" else "rm " + _validate_mock_file(action.value)
    )
    terminal = page.locator("#terminal-target")
    terminal.focus(timeout=_remaining(deadline))
    terminal.type(command, timeout=_remaining(deadline))
    terminal.press("Enter", timeout=_remaining(deadline))


def _verify_terminal_transition(frame, action, observed):
    if action.kind == "list-mock-files":
        if (
            observed.context[0] != "Files"
            or observed.terminated
            or (frame.context[0] == "Files" and observed.context != frame.context)
        ):
            raise ValueError("MiniWoB terminal fixture did not present its file listing")
    elif (
        observed.context != ("Removal", action.value, *frame.context[1:])
        or not observed.terminated
        or observed.raw_reward not in (-1, 1)
    ):
        raise ValueError("MiniWoB terminal fixture did not record the requested file removal")
    return True
