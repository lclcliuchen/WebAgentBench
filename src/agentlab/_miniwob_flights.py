"""Read local airport suggestions, calendar controls and flight choices."""

import re
from datetime import date, datetime

from ._miniwob_tickets import _ticket_row
from .browser import _remaining, _TaskError

_FIELDS = {"From": "#flight-from", "To": "#flight-to"}
_FORM = ("From", "To", "Date picker", "Search")
_CALENDAR = "#ui-datepicker-div:visible"
_SUGGESTIONS = "ul.ui-autocomplete:visible > li.ui-menu-item:nth-child(-n+24)"
_SUGGESTION = "Suggestion "
_AIRPORT = re.compile(r"(.+) \(([A-Z0-9]{3})\)")
_DATE = "%m/%d/%Y"
_MONTH = "%B %Y"
_DATE_MIN, _DATE_MAX = date(2016, 10, 1), date(2016, 12, 31)
FLIGHT_CONTROLS = (
    "#menu:not(.hide) :is(#flight-from, #flight-to, #datepicker, #search), "
    "#results:not(.hide) :is(#menu-back, .flight-price), "
    f"{_CALENDAR} a:not(.ui-state-disabled), {_SUGGESTIONS}"
)


def _flight_query(label, text):
    if (
        label not in _FIELDS
        or not isinstance(text, str)
        or not 3 <= len(text) <= 100
        or text != text.strip()
        or any(not (char.isalnum() or char in " .,'/()&-–’") for char in text)
    ):
        raise ValueError("Invalid MiniWoB airport query")
    return text


def _flight_labels(controls, deadline):
    _remaining(deadline)
    return controls.evaluate_all(
        """nodes => {
            const ids = {'flight-from': 'From', 'flight-to': 'To', datepicker: 'Date picker',
                         search: 'Search', 'menu-back': 'Back'};
            let index = 0;
            return nodes.map(node => ids[node.id] || (
                node.matches('.flight-price') ? 'Flight ' + (++index)
                : node.matches('.ui-menu-item') ? 'Suggestion ' + node.innerText.trim()
                : node.matches('.ui-datepicker-prev') ? 'Previous month'
                : node.matches('.ui-datepicker-next') ? 'Next month'
                : 'Day ' + node.innerText.trim()));
        }"""
    )


def _flight_context(controls, deadline):
    return controls.evaluate(
        r"""area => {
            const text = (node, selector) => node.querySelector(selector).innerText.trim();
            const results = area.querySelector('#results:not(.hide)');
            if (!results) {
                const calendar = area.ownerDocument.querySelector('#ui-datepicker-div');
                return ['Search', ...['#flight-from', '#flight-to', '#datepicker']
                    .map(selector => area.querySelector(selector).value),
                    calendar?.getClientRects().length ? text(calendar, '.ui-datepicker-title') : ''];
            }
            const flights = [...results.querySelectorAll('.flight-price')].map(button => {
                const price = /^Book flight for \$(\d+)$/.exec(button.innerText.trim());
                const row = button.closest('.flight');
                const duration = /^(\d+)h (\d+)m$/.exec(text(row, '.time-duration'));
                return price && duration ? price[1] + ',' + (+duration[1] * 60 + +duration[2]) : '';
            });
            return ['Results', text(results, '.flight-codes'), text(results, '.flight-date'), ...flights];
        }""",
        timeout=_remaining(deadline),
    )


def _date(value):
    parsed = datetime.strptime(value, _DATE).date()
    if value != parsed.strftime(_DATE) or not _DATE_MIN <= parsed <= _DATE_MAX:
        raise ValueError("MiniWoB flight date is outside the pinned calendar")
    return parsed


def _month(value):
    parsed = datetime.strptime(" ".join(value.split()), _MONTH).date()
    if not _DATE_MIN <= parsed <= _DATE_MAX:
        raise ValueError("MiniWoB flight month is outside the pinned calendar")
    return parsed


def _validate_flight_frame(context, labels):
    view, first, second, *remaining = context
    if view == "Search" and len(remaining) == 2:
        day, month = remaining
        for label, value in zip(_FIELDS, (first, second), strict=True):
            if value:
                _flight_query(label, value)
        if day:
            _date(day)
        if month:
            displayed = _month(month)
        if labels[:4] != _FORM or len(set(labels)) != len(labels):
            raise ValueError("Missing or duplicated MiniWoB flight controls")
        for label in labels[4:]:
            if label.startswith(_SUGGESTION) and _AIRPORT.fullmatch(
                label.removeprefix(_SUGGESTION)
            ):
                continue
            if month and label in ("Previous month", "Next month"):
                continue
            if month and re.fullmatch(r"Day (?:[1-9]|[12][0-9]|3[01])", label):
                date(displayed.year, displayed.month, int(label.removeprefix("Day ")))
                continue
            raise ValueError("Unexpected control outside the MiniWoB flight form")
    elif view == "Results" and 3 <= len(remaining) <= 5:
        if re.fullmatch(r"[A-Z0-9]{3} to [A-Z0-9]{3}", first) is None:
            raise ValueError("Invalid MiniWoB flight route")
        _date(second)
        if labels != ("Back", *(f"Flight {index}" for index in range(1, len(remaining) + 1))):
            raise ValueError("MiniWoB flight rows do not match the observed booking controls")
        for item in remaining:
            _ticket_row(item)
    else:
        raise ValueError("Invalid MiniWoB flight view")


def _matches_airport(value, target):
    airport = _AIRPORT.fullmatch(value)
    return airport is not None and target in airport.groups()


def _flight_reference(goal, frame):
    match = re.fullmatch(
        r"Book the (cheapest|shortest) one-way flight from: (.+?) to: (.+?) on (\d\d/\d\d/2016)\.",
        goal,
    )
    if not match:
        return None
    condition, origin, destination, day = match.groups()
    if frame.context[0] == "Results":
        column = 0 if condition == "cheapest" else 1
        chosen = min(
            range(len(frame.context) - 3),
            key=lambda index: _ticket_row(frame.context[index + 3])[column],
        )
        return {"type": "click", "label": f"Flight {chosen + 1}"}
    for label, value, target in zip(
        _FIELDS, frame.context[1:3], (origin, destination), strict=True
    ):
        if _matches_airport(value, target):
            continue
        for control in frame.labels[4:]:
            if control.startswith(_SUGGESTION) and _matches_airport(
                control.removeprefix(_SUGGESTION), target
            ):
                return {"type": "click", "label": control}
        return {"type": "flight-query", "label": label, "text": target} if value != target else None
    current, month = frame.context[3:5]
    if current == day:
        return {"type": "click", "label": "Search"}
    if not month:
        return {"type": "click", "label": "Date picker"}
    target, displayed = _date(day), _month(month)
    if displayed.month > target.month:
        return {"type": "click", "label": "Previous month"}
    if displayed.month < target.month:
        return {"type": "click", "label": "Next month"}
    return {"type": "click", "label": f"Day {target.day}"}


def _apply_flight_query(page, action, deadline, timeout_error):
    field = page.locator(_FIELDS[action.value])
    field.focus(timeout=_remaining(deadline))
    first_suggestion = page.locator(_SUGGESTIONS).first
    if first_suggestion.is_visible():
        field.press("Escape", timeout=_remaining(deadline))
        first_suggestion.wait_for(state="hidden", timeout=_remaining(deadline))
    # With no autocomplete delay, individual keystrokes can expose obsolete prefixes.
    field.fill(action.field_text, timeout=_remaining(deadline))
    try:
        first_suggestion.wait_for(state="visible", timeout=min(750, _remaining(deadline)))
    except timeout_error:
        _remaining(deadline)


def _choose_flight_suggestion(page, target, deadline):
    # Selecting through the focused input avoids the widget's deferred mouse focus restore.
    field = page.locator("#flight-from:focus, #flight-to:focus")
    if field.count() != 1:
        raise _TaskError("changed_controls")
    active = target.locator(".ui-state-active")
    for _ in range(page.locator(_SUGGESTIONS).count() + 1):
        if active.count():
            field.press("Enter", timeout=_remaining(deadline))
            page.locator(_SUGGESTIONS).first.wait_for(state="hidden", timeout=_remaining(deadline))
            return
        field.press("ArrowDown", timeout=_remaining(deadline))
    raise _TaskError("changed_controls")


def _wait_flight_click(page, label, deadline):
    if label == "Date picker":
        page.locator(_CALENDAR).wait_for(state="visible", timeout=_remaining(deadline))
    elif label.startswith("Day "):
        page.locator(_CALENDAR).wait_for(state="hidden", timeout=_remaining(deadline))


def _verify_flight_transition(frame, action, observed):
    previous, current = frame.context, observed.context
    if previous[0] == "Results":
        if action.value == "Back":
            return _verify_flight_back(previous, observed)
        valid = current == previous and observed.terminated
    elif action.kind == "flight-query":
        position = 1 if action.value == "From" else 2
        expected = list(previous[:4])
        expected[position] = action.field_text
        valid = tuple(expected) == current[:4]
    elif action.value.startswith(_SUGGESTION):
        airport = action.value.removeprefix(_SUGGESTION)
        valid = (
            current[0] == "Search"
            and current[3] == previous[3]
            and any(
                current[position] == airport
                and previous[position] != airport
                and current[3 - position] == previous[3 - position]
                for position in (1, 2)
            )
        )
    elif action.value == "Search":
        airports = [_AIRPORT.fullmatch(value) for value in previous[1:3]]
        if current[0] == "Results" and all(airports):
            origin, destination = (airport[2] for airport in airports)
            valid = current[1:3] == (f"{origin} to {destination}", previous[3])
        else:
            valid = current[:4] == previous[:4]
    elif action.value.startswith("Day "):
        day = int(action.value.removeprefix("Day "))
        valid = (
            current[:3] == previous[:3]
            and not current[4]
            and bool(previous[4])
            and (_date(current[3]) == _month(previous[4]).replace(day=day))
        )
    elif action.value in ("Previous month", "Next month"):
        delta = -1 if action.value == "Previous month" else 1
        valid = (
            current[:4] == previous[:4]
            and bool(current[4])
            and bool(previous[4])
            and (_month(current[4]).month - _month(previous[4]).month == delta)
        )
    else:
        valid = action.value == "Date picker" and current[:4] == previous[:4] and bool(current[4])
    if not valid or (previous[0] == "Search" and observed.terminated):
        raise ValueError("MiniWoB did not record the requested airport, date or flight interaction")
    return True


def _verify_flight_back(previous, observed):
    current = observed.context
    origin, destination = previous[1].split(" to ")
    if (
        current[0] != "Search"
        or current[3] != previous[2]
        or observed.terminated
        or not _matches_airport(current[1], origin)
        or not _matches_airport(current[2], destination)
    ):
        raise ValueError("MiniWoB did not return to the observed flight search")
    return True
