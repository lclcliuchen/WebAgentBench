const seed = Number(new URLSearchParams(location.hash.slice(1)).get("seed"));
const destination = seed % 2 === 0 ? "west" : "east";
const field = (name) => document.querySelector(`[data-testid="${name}"]`);

document.getElementById("shipment").textContent = `Shipment desk ${seed}`;
field("requested").textContent = destination;
field("send").addEventListener("click", () => {
  const confirmed = field("checked").checked && field("route").value === destination;
  field("state").textContent = confirmed ? "accepted" : "wrong";
  field("receipt").textContent = confirmed ? "route-recorded" : "rejected";
});
