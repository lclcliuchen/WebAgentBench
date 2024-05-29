const find = (name) => document.querySelector(`[data-testid="${name}"]`);

find("submit").addEventListener("click", () => {
  const value = find("entry").value;
  const approved = value === find("reference").textContent;
  find("state").value = approved ? "approved" : "invalid";
  find("receipt").hidden = !approved;
  find("receipt").value = approved ? value : "";
});
