const seed = Number(new URLSearchParams(location.hash.slice(1)).get("seed"));
const requested = seed % 2 === 0 ? "standard" : "oversize";
const control = (id) => document.querySelector(`[data-testid="${id}"]`);

control("accession").textContent = `BK-${seed}`;
control("requested").textContent = requested;
control("record").addEventListener("click", () => {
  const matches = control("bin").value === requested;
  control("state").textContent = matches ? "recorded" : "wrong-bin";
  control("receipt").textContent = matches ? "Return recorded" : "Selected bin differs";
});
