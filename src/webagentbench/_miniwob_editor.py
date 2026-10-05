"""Read and format visible text through the pinned local editor toolbar."""

import re

from .browser import _remaining, _TaskError

_STYLES = {"Bold": "bold", "Italic": "italic", "Underline": "underline"}
_STYLE_NAMES = {"bold": "Bold", "italics": "Italic", "underlined": "Underline"}
_COLORS = {
    "Red": "#e60000",
    "Orange": "#ff9900",
    "Yellow": "#ffff00",
    "Green": "#008a00",
    "Blue": "#0066cc",
    "Purple": "#9933ff",
}
_FORMATS = (*_STYLES, *_COLORS)


def _editor_span(text, target):
    if text == target and text.strip():
        return 0, len(text)
    if not target or any(character.isspace() for character in target):
        return None
    match = re.search(rf"(?<!\S){re.escape(target)}(?!\S)", text)
    return match.span() if match else None


def _editor_runs(context):
    text = context[0]
    if not text.strip() or len(text) > 512:
        raise ValueError("Invalid MiniWoB editor text")
    marks = {label: set() for label in _FORMATS}
    for item in context[1:]:
        match = re.fullmatch(r"([a-zA-Z]+):([0-9]{1,3}),([0-9]{1,3})", item)
        if match is None or match[1] not in marks:
            raise ValueError("Invalid MiniWoB editor format")
        label, start, end = match[1], int(match[2]), int(match[3])
        if not 0 <= start < end <= len(text):
            raise ValueError("Invalid MiniWoB editor range")
        indices = set(range(start, end))
        if marks[label] & indices:
            raise ValueError("MiniWoB editor repeats a style range")
        marks[label].update(indices)
    return marks


def _editor_reference(goal, frame):
    match = re.fullmatch(
        r"Using the text editor, (?:give the text (\S+)|give everything|make everything) "
        r"the (style|color) ([a-z]+)(?: and press Submit)?\s*\.",
        goal,
    )
    if not match:
        raise ValueError("Unrecognized MiniWoB editor goal")
    target = match[1] or frame.context[0]
    label = _STYLE_NAMES.get(match[3]) if match[2] == "style" else match[3].capitalize()
    span = _editor_span(frame.context[0], target)
    if label not in _FORMATS or span is None:
        raise ValueError("MiniWoB editor goal refers to unavailable text or formatting")
    if set(range(*span)) <= _editor_runs(frame.context)[label]:
        return {"type": "submit"}
    return {"type": "format-text", "label": label, "text": target}


def _read_editor(controls, deadline):
    text, fragments = controls.evaluate(
        """editor => {
            const walker = document.createTreeWalker(editor, NodeFilter.SHOW_TEXT);
            let node, index = 0;
            const fragments = [];
            while ((node = walker.nextNode())) {
                const element = node.parentElement;
                if (element.closest('.ql-cursor')) continue;
                const end = index + Array.from(node.data).length;
                const tags = [['strong', 'Bold'], ['em', 'Italic'], ['u', 'Underline']];
                for (const [tag, label] of tags) {
                    if (element.closest(tag)) fragments.push([label, index, end]);
                }
                const colored = element.closest('span[style]');
                if (colored?.style.color) fragments.push([colored.style.color, index, end]);
                index = end;
            }
            return [editor.textContent.replaceAll('\ufeff', ''), fragments];
        }""",
        timeout=_remaining(deadline),
    )
    palette = {hexadecimal: label for label, hexadecimal in _COLORS.items()}
    styles = []
    for label, start, end in fragments:
        if label not in _STYLES:
            rgb = re.fullmatch(r"rgb\((\d+),\s*(\d+),\s*(\d+)\)", label)
            if rgb is None:
                raise _TaskError("changed_controls")
            label = palette.get("#" + "".join(f"{int(part):02x}" for part in rgb.groups()))
            if label is None:
                raise _TaskError("changed_controls")
        if start != end:
            styles.append(f"{label}:{start},{end}")
    return [text, *styles]


def _apply_format(page, spec, frame, action, deadline):
    span = _editor_span(frame.context[0], action.field_text)
    if span is None:
        raise _TaskError("invalid_target")
    if set(range(*span)) <= _editor_runs(frame.context)[action.value]:
        return
    editor = page.locator(spec.context)
    if editor.text_content(timeout=_remaining(deadline)).replace("\ufeff", "") != frame.context[0]:
        raise _TaskError("changed_controls")
    editor.focus(timeout=_remaining(deadline))
    selected = editor.evaluate(
        """(editor, [start, end]) => {
            const document = editor.ownerDocument;
            const walker = document.createTreeWalker(editor, NodeFilter.SHOW_TEXT);
            let node, cursor = 0, started = false;
            const range = document.createRange();
            while ((node = walker.nextNode())) {
                if (node.parentElement.closest('.ql-cursor')) continue;
                const letters = Array.from(node.data);
                if (!started && start >= cursor && start < cursor + letters.length) {
                    range.setStart(node, letters.slice(0, start - cursor).join('').length);
                    started = true;
                }
                if (started && end <= cursor + letters.length) {
                    range.setEnd(node, letters.slice(0, end - cursor).join('').length);
                    const selection = document.getSelection();
                    selection.removeAllRanges();
                    selection.addRange(range);
                    return selection.toString();
                }
                cursor += letters.length;
            }
            return '';
        }""",
        span,
        timeout=_remaining(deadline),
    )
    if selected != action.field_text:
        raise _TaskError("changed_controls")
    # The pinned toolbar saves the browser selection 100 ms after keyup.
    page.keyboard.press("Shift")
    page.wait_for_timeout(min(125, _remaining(deadline)))
    toolbar = page.locator("#area .ql-toolbar")
    if action.value in _STYLES:
        toolbar.locator(f"button.ql-{_STYLES[action.value]}").click(timeout=_remaining(deadline))
    else:
        toolbar.locator(".ql-color .ql-picker-label").click(timeout=_remaining(deadline))
        code = _COLORS[action.value]
        toolbar.locator(f'.ql-color .ql-picker-item[data-value="{code}"]').click(
            timeout=_remaining(deadline)
        )


def _verify_editor_transition(frame, action, observed):
    if action.kind != "format-text":
        return False
    text = frame.context[0]
    if observed.context[0] != text:
        raise ValueError("MiniWoB editor changed the original text while formatting")
    indices = set(range(*_editor_span(text, action.field_text)))
    expected = _editor_runs(frame.context)
    if action.value in _COLORS:
        for label in _COLORS:
            expected[label] -= indices
    expected[action.value] |= indices
    if _editor_runs(observed.context) != expected:
        raise ValueError("MiniWoB editor did not apply the requested formatting range")
    return True
