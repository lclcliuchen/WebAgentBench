const count = document.querySelector("[data-testid=count]");
document.querySelector("[data-testid=add]").addEventListener("click", () => {
  count.value = String(Number(count.value) + 1);
});
