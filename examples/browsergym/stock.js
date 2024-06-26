const seed = Number(new URLSearchParams(location.hash.slice(1)).get("seed"));
const target = 2 + (seed % 2);
const byId = (id) => document.querySelector(`[data-testid="${id}"]`);
let count = 0;

byId("requested").textContent = target;
byId("add").addEventListener("click", () => {
  count += 1;
  byId("count").textContent = count;
});
byId("record").addEventListener("click", () => {
  const matches = count === target;
  byId("state").textContent = matches ? "accepted" : "wrong";
  byId("receipt").textContent = matches ? "stock-recorded" : "rejected";
});
