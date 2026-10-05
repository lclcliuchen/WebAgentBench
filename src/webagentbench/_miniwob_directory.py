"""Policies for the local contact cards and the synthetic agreement form."""

import re

from .browser import _remaining

_PROPERTIES = ("Phone", "Email", "Address")


def _read_directory_labels(controls, deadline):
    _remaining(deadline)
    return controls.evaluate_all(
        """nodes => nodes.map(node => {
            if (node.closest('#contact')) {
                const label = node.closest('.property').querySelector('.property-name');
                return label.textContent.trim().replace(/:$/, '');
            }
            const text = node.textContent.trim();
            if (text === '<') return 'Previous page';
            if (text === '>') return 'Next page';
            return 'Page ' + text;
        })"""
    )


def _read_directory(controls, deadline):
    return controls.evaluate(
        """area => [area.querySelector('#pagination .active a').textContent.trim(),
                    area.querySelector('#contact .name').textContent.trim()]""",
        timeout=_remaining(deadline),
    )


def _directory_reference(goal, frame):
    match = re.fullmatch(
        r"Find (\S+) in the contact book and click on their (phone number|email|address)\.", goal
    )
    if not match:
        return None
    if frame.context[1] == match[1]:
        return {"type": "click", "label": match[2].split()[0].capitalize()}
    if "Next page" in frame.labels:
        return {"type": "click", "label": "Next page"}
    return None


def _agreement_reference(goal, frame):
    if goal == "Click the cancel button.":
        return {"type": "click", "label": "Cancel"}
    match = re.fullmatch(
        r'Scroll to the bottom of the textarea, enter the name "(.+?)" then press "(Agree|Cancel)"',
        goal,
    )
    if not match:
        return None
    if frame.context[1] == "disabled":
        return {"type": "scroll-edge", "direction": "bottom"}
    if frame.value != match[1]:
        return {"type": "fill", "text": match[1]}
    return {"type": "click", "label": match[2]}


def _validate_directory_frame(mode, context, labels):
    if mode == "directory":
        page, name = context
        if page not in ("1", "2", "3", "4", "5") or not name:
            raise ValueError("Invalid MiniWoB contact page")
        expected = (
            *_PROPERTIES,
            *(("Previous page",) if page != "1" else ()),
            f"Page {page}",
            *(("Next page",) if page != "5" else ()),
        )
        if labels != expected:
            raise ValueError("MiniWoB contact controls do not match the current page")
    if mode == "agreement" and context[1] not in ("enabled", "disabled"):
        raise ValueError("Invalid MiniWoB agreement form state")


def _verify_directory_transition(mode, frame, action, observed):
    if mode == "agreement" and action.kind == "scroll-edge" and action.value == "bottom":
        if observed.context[1] != "enabled":
            raise ValueError("MiniWoB agreement did not enable its controls after scrolling")
        # The common scroll checker also verifies the observed position and extent.
        return False
    if mode != "directory" or action.kind != "click":
        return False
    if action.value in _PROPERTIES:
        if not observed.terminated or frame.context != observed.context:
            raise ValueError("MiniWoB contact selection altered the current card")
        return True
    change = {"Next page": 1, "Previous page": -1}.get(action.value, 0)
    if int(observed.context[0]) - int(frame.context[0]) != change or observed.terminated:
        raise ValueError("MiniWoB contact directory did not select the requested page")
    return True
