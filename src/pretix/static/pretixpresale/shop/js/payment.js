/*
 * The pay button says what the chosen payment method asks: each method's
 * radio carries the button's text with its amount and fee (data-pay-label).
 * Without this script the button keeps the text the page came with.
 */

function update(form) {
    const chosen = form.querySelector('input[name="payment"]:checked');
    const button = form.querySelector("button.btn-main");
    if (chosen && button && chosen.dataset.payLabel) button.textContent = chosen.dataset.payLabel;
}

function updateAll() {
    for (const form of document.querySelectorAll('form:has(input[name="payment"][data-pay-label])')) update(form);
}

document.addEventListener("change", (event) => {
    const input = event.target;
    if (input instanceof HTMLInputElement && input.name === "payment" && input.form) update(input.form);
});
// A page from the back-forward cache keeps the buyer's choice.
window.addEventListener("pageshow", updateAll);
updateAll();
