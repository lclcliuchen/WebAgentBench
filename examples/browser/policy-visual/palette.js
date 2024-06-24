const result = document.querySelector('[data-testid="result"]');

for (const button of document.querySelectorAll("button")) {
  button.addEventListener("click", () => {
    const matches = document.body.classList.contains("sample-" + button.value);
    result.textContent = matches ? "matched" : "incorrect";
  });
}
