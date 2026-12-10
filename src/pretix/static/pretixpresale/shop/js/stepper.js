/*
 * The shop's quantity steppers. Each .stepper holds a number field that works
 * on its own without scripts; this script puts a – and a + button around it
 * and makes the field read-only, so the buyer counts with the buttons. The
 * count stays within the field's min and max, a button at its limit is
 * disabled, and the new count is announced (aria-live). The buttons' labels
 * come from the stepper's data-decrease and data-increase. A count set from
 * outside (basket.js, after the basket changed) updates the buttons when an
 * input event follows it.
 */

function button(kind, label, icon) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = kind;
    b.setAttribute("aria-label", label);
    const i = document.createElement("i");
    i.className = "fa-solid " + icon;
    i.setAttribute("aria-hidden", "true");
    b.append(i);
    return b;
}

function limit(input, name) {
    const value = input.getAttribute(name);
    return value === null || value === "" ? null : Number(value);
}

function enhance(stepper) {
    const input = stepper.querySelector('input[type="number"]');
    if (!input || stepper.querySelector("button")) return;
    const minus = button("minus", stepper.dataset.decrease || "–", "fa-minus");
    const plus = button("plus", stepper.dataset.increase || "+", "fa-plus");
    input.before(minus);
    input.after(plus);
    input.readOnly = true;
    input.tabIndex = -1;
    input.setAttribute("aria-live", "polite");

    const min = limit(input, "min") ?? 0;
    const max = limit(input, "max");

    function current() {
        const n = parseInt(input.value, 10);
        return Number.isNaN(n) ? min : n;
    }

    function update() {
        const n = current();
        minus.disabled = input.disabled || n <= min;
        plus.disabled = input.disabled || (max !== null && n >= max);
    }

    function step(by) {
        let n = current() + by;
        if (n < min) n = min;
        if (max !== null && n > max) n = max;
        if (String(n) === input.value) return;
        input.value = String(n);
        input.dispatchEvent(new Event("input", { bubbles: true }));
        input.dispatchEvent(new Event("change", { bubbles: true }));
        update();
    }

    input.addEventListener("input", update);
    minus.addEventListener("click", () => step(-1));
    plus.addEventListener("click", () => step(1));
    update();
}

document.querySelectorAll(".stepper").forEach(enhance);
