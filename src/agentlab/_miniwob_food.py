"""Read and update quantities on the pinned MiniWoB menu."""

import json
import re

from .browser import _remaining

FOOD_CONTROLS = "#area .food-item .remove, #area .food-item .add, #submit-order button"
_DIETS = {"dairy", "gluten-free", "meat", "peanuts", "vegan"}
_ORDER = "Order!"


def _food_labels(controls, deadline):
    _remaining(deadline)
    return controls.evaluate_all(
        """nodes => nodes.map(node => {
            const row = node.closest('.food-item');
            if (!row) return node.innerText.trim();
            const name = row.querySelector('.item-name').innerText.trim();
            return (node.matches('.add') ? 'Add ' : 'Remove ') + name;
        })"""
    )


def _food_context(controls, deadline):
    _remaining(deadline)
    return controls.evaluate_all(
        """nodes => nodes.map(row => JSON.stringify([
            row.querySelector('.item-name').innerText.trim(),
            Array.from(row.querySelectorAll('.types img'), node => node.alt),
            Number(row.querySelector('.quantity').innerText.trim())
        ]))"""
    )


def _food_rows(context):
    rows = []
    for item in context:
        row = json.loads(item)
        if not isinstance(row, list) or len(row) != 3:
            raise ValueError("Invalid MiniWoB menu row")
        name, tags, quantity = row
        if (
            not isinstance(name, str)
            or re.fullmatch(r"[A-Za-z][A-Za-z '\-]{0,47}", name) is None
            or not isinstance(tags, list)
            or not 1 <= len(tags) <= len(_DIETS)
            or any(not isinstance(tag, str) or tag not in _DIETS for tag in tags)
            or len(set(tags)) != len(tags)
            or type(quantity) is not int
            or not 0 <= quantity <= 32
        ):
            raise ValueError("Invalid MiniWoB menu item, dietary tag or quantity")
        rows.append((name, tuple(tags), quantity))
    if len({name for name, _, _ in rows}) != len(rows):
        raise ValueError("MiniWoB menu repeats a dish")
    return rows


def _validate_food_frame(context, labels):
    expected = tuple(
        f"{verb} {name}" for name, _, _ in _food_rows(context) for verb in ("Remove", "Add")
    )
    if labels != (*expected, _ORDER):
        raise ValueError("MiniWoB menu controls do not match the visible dishes")


def _food_reference(goal, frame):
    rows = _food_rows(frame.context)
    names = {name for name, _, _ in rows}
    if goal.startswith("Order one of each item: "):
        requested = [name.strip() for name in goal.split(":", 1)[1].split(",")]
        if not requested or len(set(requested)) != len(requested) or not set(requested) <= names:
            return None
        wanted = dict.fromkeys(requested, 1)
    else:
        match = re.fullmatch(r"Order ([2-5]) items that are ([a-z-]+)", goal)
        if not match or match[2] not in _DIETS:
            return None
        dish = next((name for name, tags, _ in rows if match[2] in tags), None)
        if dish is None:
            return None
        wanted = {dish: int(match[1])}
    for name, _, quantity in rows:
        expected = wanted.get(name, 0)
        if quantity != expected:
            verb = "Add" if quantity < expected else "Remove"
            return {"type": "click", "label": f"{verb} {name}"}
    return {"type": "click", "label": _ORDER}


def _verify_food_transition(frame, action, observed):
    expected = _food_rows(frame.context)
    if action.value != _ORDER:
        verb, _, name = action.value.partition(" ")
        delta = 1 if verb == "Add" else -1
        expected = [
            (dish, tags, max(0, quantity + delta) if name == dish else quantity)
            for dish, tags, quantity in expected
        ]
    if expected != _food_rows(observed.context) or observed.terminated != (action.value == _ORDER):
        raise ValueError("MiniWoB did not record the requested menu adjustment or order")
    return True
