"""Read the known local fixture controls and visible SVG properties."""

import re

from ._miniwob_canvas import _polygon_sides
from ._miniwob_credentials import _credential_context, _credential_labels
from ._miniwob_directory import _read_directory, _read_directory_labels
from ._miniwob_editor import _read_editor
from ._miniwob_feed import _read_feed
from ._miniwob_flights import _flight_context, _flight_labels
from ._miniwob_food import _food_context, _food_labels
from ._miniwob_inbox import _read_inbox, _read_inbox_labels
from ._miniwob_terminal import _terminal_context
from ._miniwob_tickets import _read_tickets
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


def _spatial_context(controls, mode, deadline):
    if mode == "drawing":
        return controls.evaluate(
            """svg => {
                const marker = svg.querySelector('circle#circ');
                const center = [marker.cx.baseVal.value, marker.cy.baseVal.value];
                const context = [center.map(n => n.toFixed(4)).join(',')];
                const path = svg.querySelector('path[d]');
                if (path) {
                    const {x, y, width, height} = path.getBBox();
                    const bounds = [x, y, width, height].map(n => n.toFixed(4)).join(',');
                    context.push(path.getAttribute('d') + ':' + bounds);
                }
                return context;
            }""",
            timeout=_remaining(deadline),
        )
    return controls.evaluate(
        """svg => {
            const origin = svg.getBoundingClientRect();
            const shapes = [], boxes = [];
            for (const shape of svg.children) {
                const box = shape.getBoundingClientRect();
                const bounds = [box.x - origin.x, box.y - origin.y, box.width, box.height]
                    .map(n => n.toFixed(4)).join(',');
                if (shape.id === 'shape-container') {
                    boxes.push('box:' + bounds);
                } else {
                    shapes.push(shape.localName + ':' + shape.getAttribute('fill') + ':' + bounds);
                }
            }
            return [...shapes, ...boxes];
        }""",
        timeout=_remaining(deadline),
    )


def _checkbox_image(controls, deadline):
    value = controls.evaluate(
        """image => {
            const width = image.naturalWidth, height = image.naturalHeight;
            if (width < 58 || width > 80 || height < 102 || height > 125) return null;
            const canvas = document.createElement('canvas');
            canvas.width = width;
            canvas.height = height;
            const draw = canvas.getContext('2d');
            draw.drawImage(image, 0, 0);
            const pixels = draw.getImageData(0, 0, width, height).data;
            let left = width, top = height;
            for (let y = 0; y < height; y++) {
                for (let x = 0; x < width; x++) {
                    if (pixels[4 * (y * width + x)] > 70) {
                        left = Math.min(left, x);
                        top = Math.min(top, y);
                    }
                }
            }
            if (left + 50 >= width || top + 95 >= height) return null;
            let result = '';
            for (let y = 0; y < 7; y++) {
                for (let x = 0; x < 4; x++) {
                    const intensity = pixels[4 * ((top + 5 + y * 15) * width + left + 5 + x * 15)];
                    if (intensity !== 102 && intensity !== 255) return null;
                    result += intensity === 255 ? '1' : '0';
                }
            }
            return result;
        }""",
        timeout=_remaining(deadline),
    )
    if value is None:
        raise _TaskError("changed_controls")
    return value


def _day_context(controls, deadline):
    return controls.evaluate(
        """calendar => {
            const result = [];
            for (const event of calendar.querySelectorAll('.event')) {
                const start = Math.round((parseFloat(event.style.top) - 4) / 20.42);
                const end = start + Math.round(parseFloat(event.style.height) / 20);
                const name = event.id !== 'newEvent' ? 'busy'
                    : calendar.querySelector('#create-event') ? 'draft' : 'created';
                result.push(`${name}:${start},${end}`);
                if (name === 'created') result.push(event.textContent);
            }
            return result;
        }""",
        timeout=_remaining(deadline),
    )


def _read_context(page, spec, deadline):
    controls = page.locator(spec.context)
    if spec.context_mode == "credential-form":
        return _credential_context(controls, deadline)
    if spec.context_mode == "flight-menu":
        return _flight_context(controls, deadline)
    if spec.context_mode == "food-menu":
        return _food_context(controls, deadline)
    if spec.context_mode == "mock-terminal":
        return _terminal_context(controls, deadline)
    if spec.context_mode == "transformed-text":
        _remaining(deadline)
        return ["".join(controls.all_inner_texts())]
    if spec.context_mode == "market-quote":
        return [controls.inner_text(timeout=_remaining(deadline)).strip()]
    if spec.context_mode == "value":
        return [controls.input_value(timeout=_remaining(deadline))]
    if spec.context_mode == "shapes":
        return _shape_context(page, controls, deadline)
    if spec.context_mode == "expanded":
        return [controls.get_attribute("aria-expanded", timeout=_remaining(deadline))]
    if spec.context_mode in ("drawing", "transfers"):
        return _spatial_context(controls, spec.context_mode, deadline)
    if spec.context_mode == "source-text":
        _remaining(deadline)
        return controls.evaluate_all("nodes => nodes.map(node => node.value)")
    if spec.context_mode == "digit-grid":
        controls.wait_for(state="visible", timeout=_remaining(deadline))
        return [_checkbox_image(controls, deadline)]
    if spec.context_mode == "day-planner":
        return _day_context(controls, deadline)
    if spec.context_mode == "editor":
        return _read_editor(controls, deadline)
    if spec.context_mode == "inbox":
        return _read_inbox(controls, deadline)
    if spec.context_mode in ("feed-menu", "feed-selection"):
        return _read_feed(controls, deadline)
    if spec.context_mode == "directory":
        return _read_directory(controls, deadline)
    if spec.context_mode == "agreement":
        state = _scroll_state(controls, deadline)
        enabled = page.locator("#name").is_enabled(timeout=_remaining(deadline))
        return [",".join(map(str, state)), "enabled" if enabled else "disabled"]
    if spec.context_mode == "ticket-list":
        return _read_tickets(controls, deadline)
    if spec.context_mode == "search-results":
        return controls.evaluate(
            """area => [area.querySelector('#pagination .active a')?.textContent.trim() || '',
                ...Array.from(area.querySelectorAll('#page-content .search-title'),
                              item => item.textContent.trim())]""",
            timeout=_remaining(deadline),
        )
    if spec.context_mode == "swatch":
        color = controls.evaluate(
            "element => getComputedStyle(element).backgroundColor", timeout=_remaining(deadline)
        )
        match = re.fullmatch(r"rgb\((\d+), (\d+), (\d+)\)", color)
        if not match:
            raise _TaskError("changed_controls")
        return ["".join(f"{int(part):02X}" for part in match.groups())]
    if spec.context_mode == "game-board":
        _remaining(deadline)
        return controls.evaluate_all(
            """cells => cells.map(cell => cell.classList.contains('mark-x') ? 'X'
                  : cell.classList.contains('mark-o') ? 'O' : '')"""
        )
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
    if spec.context_mode in ("text", "dropdown", "number-draw", "heat-signal", "cube"):
        return [text.strip() for text in controls.all_inner_texts()]
    return _widget_context(controls, spec.context_mode, deadline)


def _read_labels(page, spec, deadline):
    if spec.labels is None:
        return []
    controls = page.locator(spec.labels)
    if spec.label_mode == "credential-form":
        return _credential_labels(controls, deadline)
    if spec.label_mode == "flight-menu":
        return _flight_labels(controls, deadline)
    if spec.label_mode == "food-menu":
        return _food_labels(controls, deadline)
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
    if spec.label_mode in ("shapes", "spatial-shapes"):
        return [f"Shape {index}" for index in range(1, controls.count() + 1)]
    if spec.label_mode == "pie":
        _remaining(deadline)
        return controls.evaluate_all(
            """nodes => {
                const spreader = nodes.find(node => node.id.endsWith('spreadertitle'));
                if (!spreader) return [];
                const titles = spreader.textContent === '-' ? nodes.filter(node => node !== spreader)
                    .map(node => node.textContent.trim()) : [];
                return ['Pie menu', ...titles];
            }"""
        )
    if spec.label_mode == "dropdown":
        _remaining(deadline)
        return controls.evaluate_all(
            """nodes => nodes.map(node => node.matches('.selectric .button') ? 'Dropdown'
                : node.innerText.trim())"""
        )
    if spec.label_mode == "movie-form":
        _remaining(deadline)
        return controls.evaluate_all(
            """inputs => inputs.map(input => {
                const row = input.closest('p, tr, .row, .field, .ui-entry');
                const label = row.textContent.trim();
                if (/genre/i.test(label)) return 'Genre';
                if (/director/i.test(label)) return 'Director';
                if (/year|released date/i.test(label)) return 'Year';
                return label;
            })"""
        )
    if spec.label_mode == "search-results":
        _remaining(deadline)
        return controls.evaluate_all(
            """nodes => {
                let index = 0;
                return nodes.map(node => node.id === 'search' ? 'Search'
                    : node.matches('.search-title') ? 'Result ' + (++index)
                    : 'Page ' + node.textContent.trim());
            }"""
        )
    if spec.label_mode == "inbox":
        return _read_inbox_labels(controls, deadline)
    if spec.label_mode == "directory":
        return _read_directory_labels(controls, deadline)
    if spec.label_mode == "ticket-list":
        return [f"Ticket {index + 1}" for index in range(controls.count())]
    if spec.label_mode == "shades":
        return [f"Shade {index}" for index in range(1, controls.count() + 1)]
    if spec.label_mode == "tiles":
        return [label for label, _, _ in _read_tiles(page, controls, deadline)]
    if spec.label_mode in ("calendar", "calendar-pages"):
        _remaining(deadline)
        return controls.evaluate_all(
            """controls => controls.map(control => {
                if (control.id === 'datepicker') return 'Date picker';
                if (control.classList.contains('ui-datepicker-prev')) return 'Previous month';
                if (control.classList.contains('ui-datepicker-next')) return 'Next month';
                return 'Day ' + control.innerText.trim();
            })"""
        )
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
