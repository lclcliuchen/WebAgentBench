"use strict";

const element = (id) => document.getElementById(id);
const hex = (bytes) => Array.from(new Uint8Array(bytes), (byte) => byte.toString(16).padStart(2, "0")).join("");
const sha256 = async (bytes) => hex(await crypto.subtle.digest("SHA-256", bytes));
const checksum = /^[0-9a-f]{64}$/;
const labelFields = [
  "case_id", "case_contract_id", "step", "observation_id", "original_action",
  "alternative_action", "rationale", "continuation",
];
const feedbackFields = ["schema_version", "source_trace_id", "source_suite_id", "labels"];

function textNode(tag, value) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  return node;
}

function definition(list, name, value) {
  const row = textNode("div");
  row.append(textNode("dt", name), textNode("dd", value));
  list.append(row);
}

function keyOf(caseId, step) {
  return JSON.stringify([caseId, step]);
}

function asciiJSON(value) {
  if (Array.isArray(value)) return "[" + value.map(asciiJSON).join(",") + "]";
  if (value !== null && typeof value === "object") {
    const items = Object.keys(value).sort().map((key) => asciiJSON(key) + ":" + asciiJSON(value[key]));
    return "{" + items.join(",") + "}";
  }
  return JSON.stringify(value).replace(/[^\x00-\x7e]/g, (character) =>
    "\\u" + character.charCodeAt(0).toString(16).padStart(4, "0")
  );
}

function exactKeys(record, keys) {
  return record !== null && typeof record === "object" && !Array.isArray(record)
    && Object.keys(record).length === keys.length
    && keys.every((key) => Object.hasOwn(record, key));
}

function rationaleValid(text, maximum) {
  return typeof text === "string" && text.length > 0 && text === text.trim()
    && [...text].length <= maximum
    && !/[\p{C}\p{Z}]/u.test(text.replaceAll(" ", ""));
}

async function verifiedPayload() {
  const raw = element("review-data").textContent;
  if (!globalThis.crypto?.subtle || await sha256(new TextEncoder().encode(raw)) !== REVIEW_PAYLOAD_SHA256) {
    throw new Error("The embedded review did not pass its integrity check.");
  }
  const payload = JSON.parse(raw);
  const images = new Set();
  for (const item of payload.review.cases) {
    if (!checksum.test(payload.resets[item.case_id])) {
      throw new Error("A reset identity is invalid.");
    }
    for (const point of item.decisions) {
      images.add(point.observation.image_id);
    }
  }
  if (images.size !== Object.keys(payload.pngs).length) {
    throw new Error("The screenshot inventory differs from the declared decisions.");
  }
  for (const digest of images) {
    const encoded = payload.pngs[digest];
    if (!checksum.test(digest) || typeof encoded !== "string"
      || encoded.length > 4 * Math.ceil(payload.limits.image_bytes / 3)) {
      throw new Error("A screenshot reference is invalid.");
    }
    const bytes = Uint8Array.from(atob(encoded), (character) => character.charCodeAt(0));
    if (bytes.length > payload.limits.image_bytes || await sha256(bytes) !== digest) {
      throw new Error("A screenshot did not pass its integrity check.");
    }
  }
  return payload;
}

function controls(data) {
  const { review, resets, pngs, limits } = data;
  const items = new Map();
  const labels = new Map();
  const drafts = new Map();
  let active = null;

  const status = (message) => { element("status").textContent = message; };
  const error = (message) => {
    element("error").textContent = message;
    element("error").hidden = !message;
  };
  const countLabel = (count, noun) => count + " " + noun + (count === 1 ? "" : "s");

  function displayValue(value) {
    if (value === null) return "Missing";
    if (value === "") return "Empty string";
    return String(value);
  }

  function actionDescription(action) {
    if (action === undefined) return "No recorded action";
    const detail = action.action;
    const value = Object.hasOwn(detail, "value") ? " · " + displayValue(detail.value) : "";
    return action.id + " · " + detail.type + " · " + detail.target + value;
  }

  function onlyLabelFields(record) {
    return Object.fromEntries(labelFields.map((field) => [field, record[field]]));
  }

  function labelFor(entry) {
    if (!drafts.has(entry.key)) {
      const record = labels.get(entry.key) || entry.point.label_template;
      drafts.set(entry.key, { ...onlyLabelFields(record), continuation: [...record.continuation] });
    }
    return drafts.get(entry.key);
  }

  function matchesPoint(entry, candidate) {
    const original = entry.point.label_template;
    return ["case_id", "case_contract_id", "step", "observation_id", "original_action"]
      .every((field) => candidate[field] === original[field]);
  }

  function validLabel(entry, candidate) {
    const actions = entry.actions;
    return exactKeys(candidate, labelFields)
      && matchesPoint(entry, candidate)
      && typeof candidate.alternative_action === "string"
      && actions.has(candidate.alternative_action)
      && candidate.alternative_action !== candidate.original_action
      && rationaleValid(candidate.rationale, limits.rationale)
      && Array.isArray(candidate.continuation)
      && candidate.continuation.length < entry.point.remaining_steps
      && candidate.continuation.every((action) => actions.has(action));
  }

  function labelManifest() {
    const ordered = [...labels.values()].sort((left, right) => {
      if (left.case_id < right.case_id) return -1;
      if (left.case_id > right.case_id) return 1;
      return left.step - right.step;
    });
    return {
      schema_version: 1,
      source_trace_id: review.source_trace_id,
      source_suite_id: review.source_suite_id,
      labels: ordered,
    };
  }

  function updateControls() {
    element("label-count").textContent = countLabel(labels.size, "saved label");
    element("download").disabled = labels.size === 0;
    for (const entry of items.values()) {
      const saved = labels.get(entry.key);
      const draft = drafts.get(entry.key);
      const changed = draft && (saved ? asciiJSON(draft) !== asciiJSON(saved)
        : draft.alternative_action || draft.rationale || draft.continuation.length);
      const badge = changed ? " · Unsaved" : (saved ? " · Saved" : "");
      const recorded = entry.point.label_template.original_action || "No action";
      entry.button.textContent = "Step " + entry.point.step + " · " + recorded + badge;
    }
    const draft = labelFor(active);
    const hasAlternative = active.actions.size > (draft.original_action === null ? 0 : 1);
    element("rationale-count").textContent = [...draft.rationale].length + " / " + limits.rationale + " characters";
    element("action-summary").textContent = !hasAlternative ? "This decision has one declared action."
      : (draft.alternative_action ? actionDescription(active.actions.get(draft.alternative_action)) : "");
    element("alternative").disabled = !hasAlternative;
    element("rationale").disabled = !hasAlternative;
    element("save").disabled = !validLabel(active, draft) || (labels.size >= limits.labels && !labels.has(active.key));
    element("remove").hidden = !labels.has(active.key);
    const exhausted = draft.continuation.length >= active.point.remaining_steps - 1;
    element("next-action").disabled = !hasAlternative || exhausted;
    element("add-action").disabled = !hasAlternative || exhausted || !element("next-action").value;
  }

  function populateOptions(select, options, selected) {
    const placeholder = textNode("option", "Choose an action");
    placeholder.value = "";
    select.replaceChildren(placeholder);
    for (const option of options) {
      const node = textNode("option", option.id);
      node.value = option.id;
      select.append(node);
    }
    select.value = selected || "";
  }

  function changeContinuation(draft, index, offset) {
    if (offset === 0) {
      draft.continuation.splice(index, 1);
    } else {
      const other = index + offset;
      [draft.continuation[index], draft.continuation[other]] = [draft.continuation[other], draft.continuation[index]];
    }
    renderContinuation();
    updateControls();
    const next = element("next-action");
    (next.disabled ? element("rationale") : next).focus();
  }

  function renderContinuation() {
    const list = element("continuation");
    const draft = labelFor(active);
    list.replaceChildren();
    for (const [index, name] of draft.continuation.entries()) {
      const li = textNode("li", actionDescription(active.actions.get(name)));
      const line = textNode("div");
      line.className = "line";
      for (const [label, offset, disabled] of [
        ["Earlier", -1, index === 0],
        ["Later", 1, index === draft.continuation.length - 1],
        ["Remove", 0, false],
      ]) {
        const button = textNode("button", label);
        button.type = "button";
        button.disabled = disabled;
        button.setAttribute("aria-label", label + " continuation step " + (index + 1));
        button.addEventListener("click", () => changeContinuation(draft, index, offset));
        line.append(button);
      }
      li.append(line);
      list.append(li);
    }
  }

  function display(entry) {
    active = entry;
    error("");
    for (const item of items.values()) item.button.removeAttribute("aria-current");
    entry.button.setAttribute("aria-current", "true");
    const item = entry.case;
    const point = entry.point;
    const observation = point.observation;
    const record = point.label_template;
    element("decision-title").textContent = item.case_id + " · Step " + point.step;
    element("goal").textContent = item.goal;
    const context = element("context");
    context.replaceChildren();
    definition(context, "Seed", item.seed);
    definition(context, "Fixture", observation.page);
    definition(context, "Recorded", actionDescription(entry.actions.get(record.original_action)));
    const image = element("screenshot");
    image.alt = "Viewport of " + observation.page + " at step " + point.step;
    image.src = "data:image/png;base64," + pngs[observation.image_id];
    const dom = element("dom");
    dom.replaceChildren();
    for (const [name, value] of Object.entries(observation.values)) definition(dom, name, displayValue(value));
    const accessibility = element("accessibility");
    accessibility.replaceChildren();
    for (const { role, name } of observation.accessibility) {
      const li = textNode("li");
      li.append(textNode("strong", role), document.createTextNode(" · " + name));
      accessibility.append(li);
    }
    if (!accessibility.children.length) accessibility.append(textNode("li", "No recorded accessible names"));
    const identities = element("identities");
    identities.replaceChildren();
    for (const [name, value] of [
      ["Source trace", review.source_trace_id],
      ["Source suite", review.source_suite_id],
      ["Case contract", record.case_contract_id],
      ["Seeded reset", resets[item.case_id]],
      ["Observation", record.observation_id],
      ["Screenshot", observation.image_id],
    ]) definition(identities, name, value);
    element("remaining").textContent = countLabel(point.remaining_steps, "action") + " available including the replacement.";
    const draft = labelFor(entry);
    populateOptions(element("alternative"), item.actions.filter(({ id }) => id !== record.original_action), draft.alternative_action);
    populateOptions(element("next-action"), item.actions, null);
    element("rationale").value = draft.rationale;
    renderContinuation();
    updateControls();
  }

  function importManifest(manifest) {
    if (!exactKeys(manifest, feedbackFields) || manifest.schema_version !== 1
      || manifest.source_trace_id !== review.source_trace_id
      || manifest.source_suite_id !== review.source_suite_id) {
      throw new Error("These labels do not match the source trace and suite on this page.");
    }
    if (!Array.isArray(manifest.labels) || manifest.labels.length < 1 || manifest.labels.length > limits.labels) {
      throw new Error("The label file has an invalid number of labels.");
    }
    const next = new Map();
    for (const candidate of manifest.labels) {
      const key = keyOf(candidate?.case_id, candidate?.step);
      const entry = items.get(key);
      if (!entry || next.has(key) || !validLabel(entry, candidate)) {
        throw new Error("A label is stale, invalid, duplicated, or outside this review.");
      }
      next.set(key, candidate);
    }
    labels.clear();
    drafts.clear();
    for (const [key, candidate] of next) labels.set(key, candidate);
    display(active);
    status("Imported " + countLabel(labels.size, "label") + " for this trace.");
  }

  element("source-summary").textContent = "Trace " + review.source_trace_id.slice(0, 16) + " · " + countLabel(review.cases.length, "case");
  element("source-summary").title = review.source_trace_id;
  for (const item of review.cases) {
    const group = textNode("section");
    const list = textNode("ul");
    group.append(textNode("h3", item.case_id), list);
    const actions = new Map(item.actions.map((action) => [action.id, action]));
    for (const point of item.decisions) {
      const key = keyOf(item.case_id, point.step);
      const button = textNode("button");
      button.type = "button";
      button.className = "case-step";
      const entry = { key, button, case: item, point, actions };
      button.addEventListener("click", () => display(entry));
      items.set(key, entry);
      const li = textNode("li");
      li.append(button);
      list.append(li);
    }
    element("case-items").append(group);
  }
  if (items.size === 0) {
    status("This trace contains no reviewable decisions.");
    return;
  }

  element("alternative").addEventListener("change", (event) => {
    labelFor(active).alternative_action = event.target.value || null;
    updateControls();
  });
  element("rationale").addEventListener("input", (event) => {
    labelFor(active).rationale = event.target.value.trim();
    updateControls();
  });
  element("next-action").addEventListener("change", updateControls);
  element("add-action").addEventListener("click", () => {
    const name = element("next-action").value;
    const draft = labelFor(active);
    if (!active.actions.has(name) || draft.continuation.length >= active.point.remaining_steps - 1) return;
    draft.continuation.push(name);
    element("next-action").value = "";
    renderContinuation();
    updateControls();
  });
  element("label-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const draft = labelFor(active);
    if (!validLabel(active, draft) || (labels.size >= limits.labels && !labels.has(active.key))) return;
    labels.set(active.key, { ...draft, continuation: [...draft.continuation] });
    status("Saved label for " + active.case.case_id + ", step " + active.point.step + ".");
    updateControls();
  });
  element("remove").addEventListener("click", () => {
    labels.delete(active.key);
    drafts.delete(active.key);
    status("Removed the saved label.");
    display(active);
    element("alternative").focus();
  });
  element("download").addEventListener("click", () => {
    if (!labels.size) return;
    const file = new Blob([asciiJSON(labelManifest()) + "\n"], { type: "application/json" });
    const url = URL.createObjectURL(file);
    const link = textNode("a");
    link.href = url;
    link.download = "browsergym-feedback-" + review.source_trace_id.slice(0, 12) + ".json";
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 3000);
    status("Downloaded " + countLabel(labels.size, "saved label") + ".");
  });
  element("import-file").addEventListener("change", async (event) => {
    const input = event.target;
    const file = input.files[0];
    if (!file) return;
    input.disabled = true;
    error("");
    try {
      if (file.size > limits.import_bytes) throw new Error("The label file exceeds its byte budget.");
      const raw = (await file.text()).trim();
      let manifest;
      try {
        manifest = JSON.parse(raw);
        if (asciiJSON(manifest) !== raw) throw new Error();
      } catch {
        throw new Error("Choose a canonical JSON label file exported by this review page.");
      }
      importManifest(manifest);
    } catch (failure) {
      error(failure.message);
    } finally {
      input.value = "";
      input.disabled = false;
    }
  });

  display(items.values().next().value);
  element("workspace").hidden = false;
  element("toolbar").hidden = false;
  status("Evidence verified. Saved labels stay in this page until you download them.");
}

verifiedPayload().then(controls).catch((error) => {
  element("status").textContent = "Review unavailable.";
  element("error").textContent = error.message;
  element("error").hidden = false;
});
