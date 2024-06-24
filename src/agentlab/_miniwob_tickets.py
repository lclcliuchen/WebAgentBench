"""Compare displayed prices and durations in the local ticket fixture."""

import re

from .browser import _remaining, _TaskError


def _read_tickets(controls, deadline):
    _remaining(deadline)
    rows = controls.evaluate_all(
        """tickets => tickets.map(ticket => [ticket.querySelector('.buy-ticket').textContent,
                                              ticket.querySelector('.time-duration').textContent])"""
    )
    prices = []
    for cost, duration in rows:
        price = re.fullmatch(r"Book for\s+\$([0-9]+)", cost.strip())
        elapsed = re.fullmatch(r"([0-9]+)h ([0-9]+)m", duration.strip())
        if not price or not elapsed:
            raise _TaskError("changed_controls")
        minutes = 60 * int(elapsed[1]) + int(elapsed[2])
        prices.append(f"{price[1]},{minutes}")
    return prices


def _ticket_row(value):
    match = re.fullmatch(r"([0-9]{2,4}),([0-9]{1,4})", value)
    if not match or not 50 <= int(match[1]) < 2000 or not 0 <= int(match[2]) < 2160:
        raise ValueError("Invalid MiniWoB displayed ticket metrics")
    return int(match[1]), int(match[2])


def _validate_ticket_frame(context, labels):
    if labels != tuple(f"Ticket {index + 1}" for index in range(len(context))):
        raise ValueError("MiniWoB ticket controls do not match the displayed results")
    for row in context:
        _ticket_row(row)


def _ticket_reference(goal, frame):
    match = re.fullmatch(
        r"Buy the ticket with the (cheapest cost|shortest duration|longest duration|most expensive cost)\.",
        goal,
    )
    if not match:
        return None
    axis = 0 if "cost" in match[1] else 1
    choose = min if match[1] in ("cheapest cost", "shortest duration") else max
    index = choose(
        range(len(frame.context)), key=lambda position: _ticket_row(frame.context[position])[axis]
    )
    return {"type": "click", "label": frame.labels[index]}


def _verify_ticket_transition(frame, action, observed):
    if action.kind != "click" or frame.context != observed.context or not observed.terminated:
        raise ValueError("MiniWoB ticket choice did not terminate against the same results")
    return True
