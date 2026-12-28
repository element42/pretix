/*
 * The event page's main button. While the basket is empty (the form carries
 * data-cart-empty), every quantity is 0, no amount is typed that is an order
 * by itself (data-amount-only) and no product's radio is picked (a
 * voucher with one use left offers radios, or a hidden field for its only
 * product, which is always picked), the form gets data-empty, which greys the
 * main button, and the button is marked aria-disabled. It is not
 * disabled: pressed anyway, it still sends the form, and the shop says what
 * is missing.
 */

function watch(form) {
    const button = form.querySelector(".btn-main");
    const fields = form.querySelectorAll('.stepper input[type="number"]');
    const amounts = form.querySelectorAll("input[data-amount-only]");
    const choices = form.querySelectorAll('input[type="radio"][name="_selected_item"]');
    if (form.querySelector('input[type="hidden"][name="_selected_item"]')) return;

    function update() {
        const empty = Array.from(fields).every((f) => !(parseInt(f.value, 10) > 0))
            && Array.from(amounts).every((a) => !(Number(a.value) > 0))
            && Array.from(choices).every((c) => !c.checked);
        form.toggleAttribute("data-empty", empty);
        if (!button) return;
        if (empty) button.setAttribute("aria-disabled", "true");
        else button.removeAttribute("aria-disabled");
    }

    form.addEventListener("input", update);
    form.addEventListener("change", update);
    update();
}

document.querySelectorAll("form[data-cart-empty]").forEach(watch);
