"""Wait for a generated quote in the pinned stock-market fixture."""

import re

from .browser import _remaining, _TaskError


def _market_cents(cents):
    if type(cents) is not int or not 1 <= cents <= 20000:
        raise ValueError("MiniWoB market quote limit must be from 1 to 20000 cents")
    return cents


def _market_reference(goal, frame):
    match = re.fullmatch(
        r"Buy ([A-Z]{3}) stock when the price is less than \$([0-9]{1,3})\.([0-9]{2})0?\.",
        goal,
    )
    if not match or frame.context != (match[1],):
        return None
    return {"type": "buy-below", "cents": int(match[2]) * 100 + int(match[3])}


def _buy_below(page, action, deadline):
    timeout = _remaining(deadline)
    bought = page.locator("#area #buy").evaluate(
        r"""(button, [limit, timeout]) => new Promise(resolve => {
            const quote = button.closest('#area').querySelector('#stock-price');
            const stop = accepted => {
                watch.disconnect();
                clearTimeout(timer);
                if (accepted) button.click();
                resolve(accepted);
            };
            const check = () => {
                const price = /^\$(\d+)\.(\d{2})0?$/.exec(quote.textContent.trim());
                if (price && Number(price[1]) * 100 + Number(price[2]) <= limit) stop(true);
            };
            const watch = new MutationObserver(check);
            const timer = setTimeout(() => stop(false), timeout);
            watch.observe(quote, {childList: true, subtree: true, characterData: true});
            check();
        })""",
        [action.number, timeout],
        timeout=timeout,
    )
    if not bought:
        raise _TaskError("timeout")


def _verify_market_transition(frame, observed):
    if (
        not observed.terminated
        or observed.raw_reward not in (-1, 1)
        or observed.context != frame.context
    ):
        raise ValueError("MiniWoB market fixture did not record a terminal result for its quote")
    return True
