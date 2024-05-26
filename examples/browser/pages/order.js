const field = (name) => document.querySelector(`[data-testid="${name}"]`);

field("calculate").addEventListener("click", () => {
  const quantity = field("quantity").valueAsNumber;
  const discount = field("discount").value === "sale" ? 3 : 0;
  const delivery = field("delivery").checked ? 5 : 0;
  field("total").value = String(12 * quantity - discount + delivery);
});
