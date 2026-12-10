/*
 * The event page's main button. While the basket is empty (the form carries
 * data-cart-empty) and every quantity is 0, the form gets data-empty, which
 * greys the main button, and the button is marked aria-disabled. It is not
 * disabled: pressed anyway, it still sends the form, and the shop says what
 * is missing.
 */

function watch(form) {
    const button = form.querySelector(".btn-main");
    const fields = form.querySelectorAll('.stepper input[type="number"]');

    function update() {
        const empty = Array.from(fields).every((f) => !(parseInt(f.value, 10) > 0));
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
