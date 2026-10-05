"""Reference decisions for revealed, selected, and remembered fixture state."""

import re
from datetime import datetime


def _click(label):
    return {"type": "click", "label": label}


def _submit():
    return {"type": "submit"}


def _ascending(task, goal, frame, initial):
    original = {}
    for observed in initial.context:
        label, value = observed.split(":")
        original[label] = int(value)
    remaining = [label for label in frame.labels if label in original]
    return _click(min(remaining, key=original.__getitem__)) if remaining else None


def _calendar(task, goal, frame, initial):
    match = re.fullmatch(r"Select ([0-9]{2}/[0-9]{2}/2016) as the date and hit submit\.", goal)
    if match is None:
        raise ValueError("Unrecognized MiniWoB calendar goal")
    if frame.value == match[1]:
        return _submit()
    if not frame.context:
        return _click("Date picker")
    desired = datetime.strptime(match[1], "%m/%d/%Y")
    displayed = datetime.strptime(" ".join(frame.context[0].split()), "%B %Y")
    if (desired.year, desired.month) == (displayed.year, displayed.month):
        return _click(f"Day {desired.day}")
    return _click("Previous month" if desired < displayed else "Next month")


def _menu(task, goal, frame, initial):
    if not goal.startswith("Select "):
        raise ValueError("Unrecognized MiniWoB menu path")
    path = goal.removeprefix("Select ").split(">")
    for i in reversed(range(len(path))):
        label = path[i]
        if label in frame.labels:
            return {"type": "click" if i == len(path) - 1 else "hover", "label": label}
    return None


def _menu_button(task, goal, frame, initial):
    if len(frame.labels) == 1:
        return _click("Menu")
    label = re.search(r'item labeled "(.+)"', goal)
    if label is not None and label[1] in frame.labels:
        return _click(label[1])
    icon = frame.context[0]
    if icon:
        for item in frame.context[1:]:
            item_label, item_icon = item.split(":")
            if item_icon == icon:
                return _click(item_label)
    if "Playback" in frame.labels:
        return {"type": "hover", "label": "Playback"}
    return None


def _form_slider(task, goal, frame, initial):
    match = re.fullmatch(
        r"Select (-?[0-9]+) with the slider, click the (1st|2nd|3rd) checkbox, then hit Submit\.",
        goal,
    )
    if match is None:
        raise ValueError("Unrecognized MiniWoB compound slider form")
    value, name = match.groups()
    if frame.context[0] != value:
        return {"type": "adjust", "label": "Slider 1", "number": int(value)}
    for label, checked in zip(frame.labels[1:], frame.checked[1:], strict=True):
        if checked != (label == name):
            return {"type": "check" if label == name else "uncheck", "label": label}
    return _submit()


def _form_radio(task, goal, frame, initial):
    match = re.fullmatch(
        r'Check the (1st|2nd|3rd) radio button and enter the number "(-?[0-9]+)" into the (1st|2nd|3rd) textbox\.',
        goal,
    )
    if match is None:
        raise ValueError("Unrecognized MiniWoB compound radio form")
    radio, number, field = match.groups()
    if not frame.checked[frame.labels.index(f"Radio {radio}")]:
        return {"type": "check", "label": f"Radio {radio}"}
    for label, current in zip(frame.labels[3:], frame.fields[3:], strict=True):
        expected = number if label == f"Text {field}" else ""
        if current != expected:
            return {"type": "fill-field", "label": label, "text": expected}
    return _submit()


def _highlight(task, goal, frame, initial):
    if task == "highlight-text-2":
        match = re.search(r"the (1st|2nd|3rd) paragraph", goal)
        if match is None:
            raise ValueError("Unrecognized MiniWoB paragraph selection goal")
        label = match[1]
    else:
        label = "Paragraph"
    desired = frame.context[frame.labels.index(label)]
    if "".join(desired.split()) == "".join(frame.context[-1].split()):
        return _submit()
    return {"type": "highlight", "label": label}


def _count_outline(task, goal, frame, initial):
    return _click(frame.context[0])


def _count_blocks(task, goal, frame, initial):
    wanted = str(sum(map(int, frame.context)))
    return _submit() if frame.value == wanted else {"type": "fill", "text": wanted}


EXPLORATION_REFERENCES = {
    "ascending-numbers": _ascending,
    "choose-date": _calendar,
    "choose-date-medium": _calendar,
    "choose-date-nodelay": _calendar,
    "click-menu": _menu,
    "click-menu-2": _menu_button,
    "count-sides": _count_outline,
    "form-sequence": _form_slider,
    "form-sequence-2": _form_radio,
    "highlight-text": _highlight,
    "highlight-text-2": _highlight,
    "visual-addition": _count_blocks,
}
