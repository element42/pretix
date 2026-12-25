/*
 * The shop's quantity steppers. Each .stepper holds a number field that works
 * on its own without scripts; this script puts a – and a + button around it
 * and makes the field read-only, so the buyer counts with the buttons. The
 * count stays within the field's min and max, a button at its limit is
 * disabled, and the new count is announced (aria-live). The buttons' labels
 * come from the stepper's data-decrease and data-increase. A count set from
 * outside (basket.js, after the basket changed) updates the buttons when an
 * input event follows it. A product sold from a minimum per order (data-least)
 * goes from none to that minimum in one press, and back; its variations
 * (data-product) count together.
 *
 * On a voucher's page the form's data-voucher-uses are shared by its rows: a
 * row goes up to its own limit (data-own-max, empty for none) but no further
 * than the uses less the other rows' counts, and every row's buttons follow a
 * change to any count.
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
    const least = limit(input, "data-least") ?? 0;
    const shared = input.closest("[data-voucher-uses]");

    function count(field) {
        const n = parseInt(field.value, 10);
        return Number.isNaN(n) ? 0 : n;
    }

    // What the product's other variations count towards its minimum per order.
    function otherRows() {
        if (!least || !input.form) return 0;
        return Array.from(input.form.querySelectorAll(".stepper input[data-product]"))
            .filter((field) => field !== input && field.dataset.product === input.dataset.product)
            .reduce((sum, field) => sum + count(field), 0);
    }

    function current() {
        const n = parseInt(input.value, 10);
        return Number.isNaN(n) ? min : n;
    }

    function max() {
        if (!shared || !("ownMax" in input.dataset)) return limit(input, "max");
        const own = input.dataset.ownMax === "" ? null : Number(input.dataset.ownMax);
        let others = 0;
        shared.querySelectorAll('.stepper input[type="number"]').forEach((field) => {
            if (field !== input) others += count(field);
        });
        const room = Math.max(Number(shared.dataset.voucherUses) - others, 0);
        return own === null ? room : Math.min(own, room);
    }

    function update() {
        const n = current();
        const most = max();
        minus.disabled = input.disabled || n <= min;
        plus.disabled = input.disabled || (most !== null && n >= most);
    }

    function step(by) {
        const most = max();
        let n = current() + by;
        // No count between none and what the product still needs for its minimum.
        const needed = Math.max(least - otherRows(), 0);
        if (n > 0 && n < needed) n = by > 0 ? needed : 0;
        if (n < min) n = min;
        if (most !== null && n > most) n = most;
        if (String(n) === input.value) return;
        input.value = String(n);
        input.dispatchEvent(new Event("input", { bubbles: true }));
        input.dispatchEvent(new Event("change", { bubbles: true }));
        update();
    }

    (shared || input).addEventListener("input", update);
    minus.addEventListener("click", () => step(-1));
    plus.addEventListener("click", () => step(1));
    update();
}

document.querySelectorAll(".stepper").forEach(enhance);
