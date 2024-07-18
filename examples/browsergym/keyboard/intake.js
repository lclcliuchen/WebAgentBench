const byTestId = (id) => document.querySelector(`[data-testid="${id}"]`);
const seed = Number(new URLSearchParams(location.hash.slice(1)).get("seed"));
const reference = String(100 + (seed % 900));
const input = byTestId("reference");
const state = byTestId("state");
const receipt = byTestId("receipt");
const submissions = byTestId("submissions");

byTestId("requested").textContent = reference;

document.querySelector("#intake").addEventListener("submit", (event) => {
  event.preventDefault();
  if (state.textContent !== "editing") return;
  submissions.textContent = "1";
  const accepted = input.value === reference;
  state.textContent = accepted ? "accepted" : "rejected";
  receipt.textContent = accepted ? "exception-recorded" : "reference-mismatch";
});

input.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || state.textContent !== "editing") return;
  event.preventDefault();
  input.value = "";
  state.textContent = "rejected";
  receipt.textContent = "entry-cancelled";
});
