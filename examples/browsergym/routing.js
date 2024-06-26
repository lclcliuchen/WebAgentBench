const seed = Number(new URLSearchParams(location.hash.slice(1)).get("seed"));
const target = seed % 2 === 0 ? "west" : "east";
const byId = (id) => document.querySelector(`[data-testid="${id}"]`);

byId("requested").textContent = target;
byId("send").addEventListener("click", () => {
  const matches = byId("route").value === target && byId("checked").checked;
  byId("state").textContent = matches ? "accepted" : "wrong";
  byId("receipt").textContent = matches ? "route-recorded" : "rejected";
});
