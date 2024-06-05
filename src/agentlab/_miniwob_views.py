"""Read the known local fixture controls and visible SVG properties."""

from .browser import _remaining, _TaskError


def _shape_context(page, controls, deadline):
    observed = []
    for control in controls.all():
        color = control.get_attribute("fill", timeout=_remaining(deadline))
        symbol = None
        if control.and_(page.locator("circle")).count():
            kind = "circle"
            extent = 2 * float(control.get_attribute("r", timeout=_remaining(deadline)))
        elif control.and_(page.locator("rect")).count():
            kind = "rectangle"
            extent = float(control.get_attribute("width", timeout=_remaining(deadline)))
        elif control.and_(page.locator("polygon")).count():
            kind = "triangle"
            points = control.get_attribute("points", timeout=_remaining(deadline))
            xs = [float(point.split(",")[0]) for point in points.split()]
            extent = max(xs) - min(xs)
        else:
            symbol = control.text_content(timeout=_remaining(deadline))
            kind = "digit" if symbol.isdecimal() else "letter"
            extent = float(
                control.get_attribute("font-size", timeout=_remaining(deadline)).removesuffix("px")
            )
        size = "large" if extent >= 20 else "small"
        parts = (size, color, kind, symbol) if symbol is not None else (size, color, kind)
        observed.append(" ".join(parts))
    return observed


def _read_context(page, spec, deadline):
    controls = page.locator(spec.context)
    if spec.context_mode == "value":
        return [controls.input_value(timeout=_remaining(deadline))]
    if spec.context_mode == "shapes":
        return _shape_context(page, controls, deadline)
    if spec.context_mode == "expanded":
        return [controls.get_attribute("aria-expanded", timeout=_remaining(deadline))]
    return [text.strip() for text in controls.all_inner_texts()]


def _read_labels(page, spec, deadline):
    if spec.labels is None:
        return []
    controls = page.locator(spec.labels)
    if spec.fixed_labels:
        count = controls.count()
        if count != len(spec.fixed_labels) and (count or not spec.label_can_disappear):
            raise _TaskError("changed_controls")
        return list(spec.fixed_labels[:count])
    if spec.label_mode == "id":
        return [
            control.get_attribute("id", timeout=_remaining(deadline)) for control in controls.all()
        ]
    if spec.label_mode == "shapes":
        return [f"Shape {index}" for index in range(1, controls.count() + 1)]
    if spec.label_mode == "tree":
        labels = []
        for control in controls.all():
            if control.and_(page.locator(".expandable-hitarea")).count():
                name = control.locator("xpath=following-sibling::span[1]").inner_text(
                    timeout=_remaining(deadline)
                )
                labels.append(f"Open {name}")
            else:
                labels.append(f"Choose {control.inner_text(timeout=_remaining(deadline))}")
        return labels
    return [label.strip() for label in controls.all_inner_texts()]
