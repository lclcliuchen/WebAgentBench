"""Create a self-contained BrowserGym review and feedback authoring page."""

from base64 import b64encode
from hashlib import sha256
from importlib.resources import files

from .browsergym import _MAX_IMAGE_BYTES, BrowserGymTrace
from .browsergym_feedback import (
    _MAX_FEEDBACK_BYTES,
    _MAX_LABELS,
    _MAX_RATIONALE,
    browsergym_review,
)
from .model import fingerprint, json_text

DEFAULT_BROWSERGYM_REVIEW_UI_BYTES = 20 << 20

_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<title>BrowserGym Review</title>
<style>{style}</style>
</head>
<body>
<a class="skip-link" href="#decision">Skip to current decision</a>
<header class="header">
  <div>
    <h1>BrowserGym Review</h1>
    <p id="source-summary"></p>
  </div>
  <div id="toolbar" class="toolbar" hidden>
    <span id="label-count"></span>
    <label class="file-control"><span>Import labels</span>
      <input id="import-file" type="file" accept="application/json,.json">
    </label>
    <button id="download" type="button" disabled>Download labels</button>
  </div>
</header>
<p id="status" class="status" role="status">Verifying embedded evidence…</p>
<p id="error" class="error" role="alert" hidden></p>
<main id="workspace" class="workspace" hidden>
  <nav aria-label="Cases and decisions" class="cases" id="case-list">
    <h2>Cases</h2>
    <div id="case-items"></div>
  </nav>
  <section id="decision" class="evidence" aria-labelledby="decision-title" tabindex="-1">
    <h2 id="decision-title"></h2>
    <p id="goal"></p>
    <dl id="context"></dl>
    <figure>
      <img id="screenshot" alt="" width="320" height="200">
      <figcaption>Viewport immediately before the decision</figcaption>
    </figure>
    <div class="observation">
      <section aria-labelledby="dom-title">
        <h3 id="dom-title">DOM values</h3>
        <dl id="dom"></dl>
      </section>
      <section aria-labelledby="ax-title">
        <h3 id="ax-title">Accessibility</h3>
        <ul id="accessibility"></ul>
      </section>
    </div>
    <details>
      <summary>Evidence identities</summary>
      <dl id="identities"></dl>
    </details>
  </section>
  <section class="author" aria-labelledby="author-title">
    <h2 id="author-title">Author a correction</h2>
    <p id="remaining"></p>
    <form id="label-form">
      <label for="alternative">Alternative action</label>
      <select id="alternative" required></select>
      <p id="action-summary" class="muted"></p>
      <fieldset>
        <legend>Continuation</legend>
        <ol id="continuation"></ol>
        <label for="next-action">Next continuation action</label>
        <div class="line">
          <select id="next-action"></select>
          <button id="add-action" type="button">Add step</button>
        </div>
      </fieldset>
      <label for="rationale">Rationale</label>
      <textarea id="rationale" rows="5" maxlength="1024" required aria-describedby="rationale-count"></textarea>
      <p id="rationale-count" class="muted"></p>
      <div class="line">
        <button id="save" type="submit" disabled>Save label</button>
        <button id="remove" type="button" hidden>Remove saved label</button>
      </div>
    </form>
  </section>
</main>
<noscript><p class="error">JavaScript is required to verify evidence and author labels.</p></noscript>
<script id="review-data" type="application/json">{payload}</script>
<script>{script}</script>
</body>
</html>
"""


def _sha256_csp(contents):
    return "sha256-" + b64encode(sha256(contents.encode("utf-8")).digest()).decode("ascii")


def _script_data(value):
    return json_text(value).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def write_browsergym_review_ui(
    source: BrowserGymTrace,
    stream,
    *,
    case_id: str | None = None,
    step: int | None = None,
    max_bytes: int = DEFAULT_BROWSERGYM_REVIEW_UI_BYTES,
):
    """Write a bounded standalone HTML page for authoring trace-bound feedback."""
    if type(max_bytes) is not int or not 1 <= max_bytes <= DEFAULT_BROWSERGYM_REVIEW_UI_BYTES:
        raise ValueError("BrowserGym review page byte limit is outside the supported range")
    review = browsergym_review(source, case_id=case_id, step=step)
    resets = {row["id"]: fingerprint(row["reset"]) for row in source.to_dict()["cases"]}
    assets = {}
    for case in review["cases"]:
        for decision in case["decisions"]:
            image_id = decision["observation"]["image_id"]
            if image_id not in assets:
                assets[image_id] = b64encode(source.png(image_id)).decode("ascii")
    payload = _script_data(
        {
            "review": review,
            "resets": {case["case_id"]: resets[case["case_id"]] for case in review["cases"]},
            "pngs": assets,
            "limits": {
                "labels": _MAX_LABELS,
                "rationale": _MAX_RATIONALE,
                "import_bytes": _MAX_FEEDBACK_BYTES,
                "image_bytes": _MAX_IMAGE_BYTES,
            },
        }
    )
    bundle = files("webagentbench._browsergym_review")
    style = bundle.joinpath("review.css").read_text(encoding="utf-8")
    digest = sha256(payload.encode("ascii")).hexdigest()
    script = f'const REVIEW_PAYLOAD_SHA256 = "{digest}";\n' + bundle.joinpath(
        "review.js"
    ).read_text(encoding="utf-8")
    csp = (
        f"default-src 'none'; script-src '{_sha256_csp(script)}'; "
        f"style-src '{_sha256_csp(style)}'; img-src data:; "
        "connect-src 'none'; worker-src 'none'; object-src 'none'; "
        "base-uri 'none'; frame-src 'none'; form-action 'none'"
    )
    page = _HTML.format(csp=csp, style=style, script=script, payload=payload)
    size = len(page.encode("utf-8"))
    if size > max_bytes:
        raise ValueError("BrowserGym review page exceeds its byte budget; select a case or step")
    stream.write(page)
    return {
        "review_id": review["review_id"],
        "source_trace_id": review["source_trace_id"],
        "cases": len(review["cases"]),
        "decisions": sum(len(case["decisions"]) for case in review["cases"]),
        "images": len(assets),
        "bytes": size,
    }
