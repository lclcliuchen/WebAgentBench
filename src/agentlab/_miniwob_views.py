"""Read the known local fixture controls and visible SVG properties."""

import re

from ._miniwob_canvas import _polygon_sides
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


def _scroll_state(control, deadline):
    return control.evaluate(
        "area => [area.scrollTop, area.scrollHeight - area.clientHeight]",
        timeout=_remaining(deadline),
    )


def _widget_context(controls, mode, deadline):
    if mode == "scroll":
        return [",".join(map(str, _scroll_state(controls, deadline)))]
    if mode == "translation":
        translation = controls.get_attribute("transform", timeout=_remaining(deadline))
        return [translation.removeprefix("translate(").removesuffix(")") if translation else "0,0"]
    items = controls.all()
    if mode == "points":
        points = []
        for marker in items:
            x = marker.get_attribute("cx", timeout=_remaining(deadline))
            y = marker.get_attribute("cy", timeout=_remaining(deadline))
            points.append(f"{x},{y}")
        return points
    if mode == "bounds":
        bounds = []
        for item in items:
            box = item.bounding_box(timeout=_remaining(deadline))
            if box is None:
                raise _TaskError("changed_controls")
            bounds.append(
                ",".join(format(box[part], ".9g") for part in ("x", "y", "width", "height"))
            )
        return bounds
    if mode == "cards":
        result = []
        for item in items:
            index = int(item.get_attribute("data-index", timeout=_remaining(deadline))) + 1
            number = item.inner_text(timeout=_remaining(deadline)).strip()
            result.append(f"Card {index}:{number}")
        return result
    if mode == "shades":
        colors = ("red", "green", "blue")
        shades = []
        for item in items:
            style = item.get_attribute("style", timeout=_remaining(deadline))
            rgb = re.search(r"rgb\((\d+),\s*(\d+),\s*(\d+)\)", style)
            if rgb is None:
                raise _TaskError("changed_controls")
            shades.append(colors[max(range(3), key=lambda index: int(rgb[index + 1]))])
        return shades
    raise ValueError(f"Unknown MiniWoB widget observation {mode!r}")


def _read_tiles(page, controls, deadline):
    tiles = []
    for tile in controls.all():
        if tile.and_(page.locator("text")).count():
            box = tile.bounding_box(timeout=_remaining(deadline))
            if box is None:
                raise _TaskError("changed_controls")
            x, y = box["x"], box["y"]
            value = tile.text_content(timeout=_remaining(deadline))
        else:
            x = float(tile.get_attribute("x", timeout=_remaining(deadline))) + 5
            y = float(tile.get_attribute("y", timeout=_remaining(deadline))) + 50
            value = None
        tiles.append((f"Tile {round(x)} {round(y)}", tile, value))
    return sorted(tiles, key=lambda tile: tile[0])


def _menu_icon(control, deadline):
    icons = control.locator(".ui-icon").all()
    for icon in icons:
        classes = icon.get_attribute("class", timeout=_remaining(deadline)).split()
        for kind in classes:
            if kind.startswith("ui-icon-") and not kind.startswith("ui-icon-caret"):
                return kind
    return ""


def _read_context(page, spec, deadline):
    controls = page.locator(spec.context)
    if spec.context_mode == "value":
        return [controls.input_value(timeout=_remaining(deadline))]
    if spec.context_mode == "shapes":
        return _shape_context(page, controls, deadline)
    if spec.context_mode == "expanded":
        return [controls.get_attribute("aria-expanded", timeout=_remaining(deadline))]
    if spec.context_mode == "selection":
        selection = page.locator("#area").evaluate(
            """area => {
                const selected = area.ownerDocument.getSelection();
                return selected && area.contains(selected.anchorNode) &&
                       area.contains(selected.focusNode) ? selected.toString() : '';
            }""",
            timeout=_remaining(deadline),
        )
        return [*[text.strip() for text in controls.all_inner_texts()], selection.strip()]
    if spec.context_mode == "blocks":
        blocks = [
            container.locator(".addition-block:visible").count() for container in controls.all()
        ]
        return [str(count) for count in blocks]
    if spec.context_mode == "tiles":
        return [
            f"{label}:{value}"
            for label, _, value in _read_tiles(page, controls, deadline)
            if value is not None
        ]
    if spec.context_mode == "menu-icons":
        goal = _menu_icon(page.locator("#query"), deadline)
        observed = []
        for control in controls.all():
            icon = _menu_icon(control, deadline)
            if icon:
                label = control.inner_text(timeout=_remaining(deadline)).strip()
                observed.append(f"{label}:{icon}")
        return [goal, *observed]
    if spec.context_mode == "polygon":
        rows = controls.evaluate(
            """canvas => {
                const {width, height} = canvas;
                if (width !== 150 || height !== 100) return [];
                const pixels = canvas.getContext('2d').getImageData(0, 0, width, height).data;
                const rows = [];
                for (let y = 0; y < height; y++) {
                    let left = width, right = -1;
                    for (let x = 0; x < width; x++) {
                        if (pixels[(y * width + x) * 4 + 3] >= 128) {
                            left = Math.min(left, x);
                            right = x;
                        }
                    }
                    if (right >= 0) rows.push([y, left, right]);
                }
                return rows;
            }""",
            timeout=_remaining(deadline),
        )
        return [str(_polygon_sides(rows))]
    if spec.context_mode == "text":
        return [text.strip() for text in controls.all_inner_texts()]
    return _widget_context(controls, spec.context_mode, deadline)


def _read_labels(page, spec, deadline):
    if spec.labels is None:
        return []
    controls = page.locator(spec.labels)
    if spec.fixed_labels:
        count = controls.count()
        if count != len(spec.fixed_labels) and (count or not spec.label_can_disappear):
            raise _TaskError("changed_controls")
        return list(spec.fixed_labels[:count])
    if spec.label_attribute:
        return [
            control.get_attribute(spec.label_attribute, timeout=_remaining(deadline))
            for control in controls.all()
        ]
    if spec.label_mode == "id":
        return [
            control.get_attribute("id", timeout=_remaining(deadline)) for control in controls.all()
        ]
    if spec.label_mode == "shapes":
        return [f"Shape {index}" for index in range(1, controls.count() + 1)]
    if spec.label_mode == "shades":
        return [f"Shade {index}" for index in range(1, controls.count() + 1)]
    if spec.label_mode == "tiles":
        return [label for label, _, _ in _read_tiles(page, controls, deadline)]
    if spec.label_mode == "calendar":
        return [
            (
                "Date picker"
                if control.and_(page.locator("#datepicker")).count()
                else f"Day {control.inner_text(timeout=_remaining(deadline)).strip()}"
            )
            for control in controls.all()
        ]
    if spec.label_mode == "calendar-pages":
        result = []
        for control in controls.all():
            if control.and_(page.locator("#datepicker")).count():
                result.append("Date picker")
            elif control.and_(page.locator(".ui-datepicker-prev")).count():
                result.append("Previous month")
            elif control.and_(page.locator(".ui-datepicker-next")).count():
                result.append("Next month")
            else:
                result.append(f"Day {control.inner_text(timeout=_remaining(deadline)).strip()}")
        return result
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
