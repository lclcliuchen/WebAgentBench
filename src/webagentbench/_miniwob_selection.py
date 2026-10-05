"""Reference decisions and checks for local menus, color and board controls."""

import re
from functools import lru_cache

_NAMED_COLORS = dict(
    black="000000",
    white="FFFFFF",
    aqua="00FFFF",
    blue="0000FF",
    gray="808080",
    green="008000",
    lime="00FF00",
    maroon="800000",
    navy="000080",
    olive="808000",
    purple="800080",
    red="FF0000",
    silver="C0C0C0",
    teal="008080",
    yellow="FFFF00",
    pink="FFC0CB",
    magenta="FF00FF",
    gold="FFD700",
    orange="FFA500",
)
_DROPDOWN_OPTIONS = ("5ft 9in", "5ft 10in", "5ft 11in", "6 ft", "6ft 1in", "6ft 2in")
_BOARD_LINES = (
    (0, 1, 2),
    (3, 4, 5),
    (6, 7, 8),
    (0, 3, 6),
    (1, 4, 7),
    (2, 5, 8),
    (0, 4, 8),
    (2, 4, 6),
)
_BOARD_PRIORITY = (4, 0, 2, 6, 8, 1, 3, 5, 7)


def _hex_color(text):
    return re.fullmatch(r"[0-9A-F]{6}", text) is not None


def _pie_reference(task, goal, frame):
    target = re.fullmatch(
        r'Expand the pie menu below and click on the item labeled "([A-Za-z0-9])"\.', goal
    )
    if not target:
        raise ValueError("Unrecognized MiniWoB pie menu goal")
    if len(frame.labels) == 1:
        return {"type": "click", "label": "Pie menu"}
    return {"type": "click", "label": target[1]} if target[1] in frame.labels else None


def _dropdown_reference(task, goal, frame):
    target = re.fullmatch(
        r'Choose ([a-z0-9 ]+) from the dropdown, then click the button labeled "(Yes|No|Maybe)"\.',
        goal,
    )
    if not target or target[1] not in _DROPDOWN_OPTIONS:
        raise ValueError("Unrecognized MiniWoB dropdown goal")
    if frame.context == (target[1],):
        return {"type": "click", "label": target[2]}
    return {"type": "click", "label": target[1] if target[1] in frame.labels else "Dropdown"}


def _color_reference(task, goal, frame):
    if task == "use-colorwheel-2":
        color = frame.context[0]
    else:
        target = re.fullmatch(r"Select ([a-z]+) with the color picker and hit Submit\.", goal)
        if not target or target[1] not in _NAMED_COLORS:
            raise ValueError("Unrecognized MiniWoB named color")
        color = _NAMED_COLORS[target[1]]
    return {"type": "submit"} if color == frame.value else {"type": "fill", "text": color}


def _winner(board, marker):
    return any(all(board[slot] == marker for slot in line) for line in _BOARD_LINES)


def _put(board, position, marker):
    return (*board[:position], marker, *board[position + 1 :])


@lru_cache(maxsize=8192)
def _board_score(board, turn):
    vacant = board.count("")
    if _winner(board, "X"):
        return 1 + vacant
    if _winner(board, "O"):
        return -1 - vacant
    if not vacant:
        return 0
    next_turn = "O" if turn == "X" else "X"
    choose = max if turn == "X" else min
    return choose(
        _board_score(_put(board, position, turn), next_turn)
        for position, cell in enumerate(board)
        if not cell
    )


def _board_reference(task, goal, frame):
    choices = [position for position in _BOARD_PRIORITY if not frame.context[position]]
    if not choices:
        return None
    position = max(choices, key=lambda index: _board_score(_put(frame.context, index, "X"), "O"))
    return {"type": "click", "label": frame.labels[position]}


def _validate_selection_frame(mode, context_mode, context, labels):
    if mode == "pie" and labels:
        if (
            labels[0] != "Pie menu"
            or len(labels) not in (1, 5, 6, 7, 8, 9)
            or len(set(labels)) != len(labels)
            or any(re.fullmatch(r"[A-Za-z0-9]", label) is None for label in labels[1:])
        ):
            raise ValueError("Invalid MiniWoB radial menu observation")
    if mode == "dropdown":
        if (
            labels != ("Dropdown", "Yes", "No", "Maybe")
            and labels != ("Dropdown", *_DROPDOWN_OPTIONS, "Yes", "No", "Maybe")
        ) or context[0] not in ("", *_DROPDOWN_OPTIONS):
            raise ValueError("Invalid MiniWoB dropdown observation")
    if context_mode == "swatch" and not _hex_color(context[0]):
        raise ValueError("Invalid MiniWoB color swatch")
    if context_mode == "game-board" and (
        any(cell not in ("", "X", "O") for cell in context)
        or abs(context.count("X") - context.count("O")) > 1
        or (_winner(context, "X") and _winner(context, "O"))
    ):
        raise ValueError("Invalid MiniWoB game board")


def _verify_selection_transition(mode, context_mode, frame, action, observed, positions):
    if mode == "pie" and action.kind == "click":
        if action.value == "Pie menu":
            if not observed.labels or (len(frame.labels) == 1) == (len(observed.labels) == 1):
                raise ValueError("MiniWoB trace did not toggle the pie menu")
        elif observed.labels or not observed.terminated:
            raise ValueError("MiniWoB trace still shows the pie menu after choosing an item")
    if mode == "dropdown" and action.kind == "click":
        if action.value in _DROPDOWN_OPTIONS and (
            observed.context != (action.value,) or len(observed.labels) != 4
        ):
            raise ValueError("MiniWoB trace did not choose the requested dropdown option")
        if action.value == "Dropdown" and (
            len(frame.labels) == len(observed.labels) or frame.context != observed.context
        ):
            raise ValueError("MiniWoB trace did not toggle the dropdown")
        return action.value in _DROPDOWN_OPTIONS
    if context_mode == "game-board" and action.kind == "click":
        index = positions[0]
        if frame.context[index] or observed.context[index] != "X":
            raise ValueError("MiniWoB trace did not mark the requested free cell")
        changes = [
            (before, after)
            for pos, (before, after) in enumerate(zip(frame.context, observed.context, strict=True))
            if pos != index and before != after
        ]
        if changes not in ([], [("", "O")]) or (not changes and not observed.terminated):
            raise ValueError("MiniWoB trace has an invalid opponent move")
        return True
    return False


SELECTION_REFERENCES = {
    "click-pie": _pie_reference,
    "click-pie-nodelay": _pie_reference,
    "form-sequence-3": _dropdown_reference,
    "tic-tac-toe": _board_reference,
    "use-colorwheel": _color_reference,
    "use-colorwheel-2": _color_reference,
}
