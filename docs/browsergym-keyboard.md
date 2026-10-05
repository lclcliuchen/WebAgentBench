# Exercise form controls with the keyboard

Use a typed `press` action on a declared fixture element. A script or local
policy selects the action by ID. The action sends one named key to that
element while respecting the current case deadline.

```json
{"id":"submit","action":{"type":"press","target":"reference","value":"Enter"}}
```

The action accepts Enter, Escape, Tab, Space, Backspace, Delete, Home, End,
ArrowUp, ArrowDown, ArrowLeft, and ArrowRight. The target is the element's
`data-testid` inside the sealed fixture.

```sh
python -m pip install -e '.[browsergym]'
python -m playwright install chromium

webagentbench benchmark browsergym examples/browsergym/keyboard/dataset.json \
  examples/browsergym/keyboard/plan.json examples/browsergym/keyboard/suite.json \
  keyboard-trace.json
webagentbench benchmark browsergym-replay keyboard-trace.json --rerun
```

The suite observes actual form events, receipts, and submission counts across
five scenarios. Seeds 42 and 43 reset the requested reference and clear the form
before each case. Enter submits the current reference. Escape cancels while
the form is open and leaves the submission count at zero.

| Case | Last observation | Reward | Terminated | Truncated |
| --- | --- | ---: | --- | --- |
| Matching reference | Accepted | 1 | Yes | No |
| Matching reference on the last step | Accepted | 1 | Yes | Yes |
| Escape | Cancelled | 0 | Yes | No |
| Wrong reference | Rejected | 0 | Yes | No |
| Step limit after typing | Editing | 0 | No | Yes |

Review each recorded DOM frame, accessibility snapshot, and screenshot through
the same tools used by other sealed BrowserGym suites. [BrowserGym review commands](browsergym.md#review-and-correct-a-browsergym-decision-locally)

## Stabilize screenshots of focused text

A screenshot can catch the focused text caret at different points in its
blink cycle. Set `"screenshot_caret": "hide"` on cases that need stable
capture. Chromium applies this option in each sealed document before its
first observation. The case contract records the capture choice alongside
its seed and action budget. Pair trace comparisons on the same capture choice.

Existing case declarations use BrowserGym's original capture when the option
is absent. The [model checkpoint example](../examples/browsergym/keyboard/model-checkpoint.py)
enables the stable capture and verifies all five keyboard cases.
