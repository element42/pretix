/*
 * The shop's form messages. When a form is sent while it still misses
 * something, the browser's own bubble is replaced by a sentence under each
 * field that misses something: a red icon and the reason, in the shop's
 * language (the words come from <body data-message-*>). The field gets a
 * dimmed red border (aria-invalid), the first such field takes focus and its
 * sentence is announced. While the buyer types, the sentence follows the
 * field and goes once the field is right.
 *
 * An error the server returned (the shop renderer gives it as a .field-error
 * the field names in aria-describedby) stays until the buyer sends the form
 * again: then this script takes that sentence over, so a field never has two.
 * The pattern follows the FormControl component of the XYZA framework.
 */

const words = document.body.dataset;
let firstInvalid = null;
let nextId = 0;

/* The sentence for a field that misses something. */
function messageFor(field) {
    const validity = field.validity;
    if (validity.valueMissing) return words.messageRequired;
    if (validity.typeMismatch && field.type === "email") return words.messageEmail;
    if (validity.rangeUnderflow && field.dataset.messageMin) return field.dataset.messageMin;
    if (validity.customError) return field.validationMessage;
    return words.messageInvalid;
}

/* The element the sentence goes after: the field, or the label around a choice. */
function anchorOf(field) {
    return field.closest(".checkbox, .radio, .input-group, .amount") || field;
}

/* The field's sentence, if this script has shown one. */
function errorOf(field) {
    const id = field.dataset.fieldError;
    return id ? document.getElementById(id) : null;
}

/* The sentence the server gave the field, if it has one. */
function serverErrorOf(field) {
    const ids = (field.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean);
    return ids.map((id) => document.getElementById(id)).find((e) => e && e.classList.contains("field-error")) || null;
}

function describedBy(field, id, present) {
    const ids = (field.getAttribute("aria-describedby") || "").split(/\s+/).filter((t) => t && t !== id);
    if (present) ids.push(id);
    if (ids.length) field.setAttribute("aria-describedby", ids.join(" "));
    else field.removeAttribute("aria-describedby");
}

function show(field) {
    let error = errorOf(field);
    if (!error) {
        // Choices of one radio group share one sentence.
        const group = field.type === "radio" && field.form && field.name
            ? Array.from(field.form.elements).filter((f) => f.type === "radio" && f.name === field.name)
            : [field];
        error = group.map(errorOf).find(Boolean) || group.map(serverErrorOf).find(Boolean);
        if (!error) {
            error = document.createElement("div");
            error.className = "field-error";
            error.id = `field-error-${++nextId}`;
            const icon = document.createElement("i");
            icon.className = "fa-solid fa-circle-exclamation";
            icon.setAttribute("aria-hidden", "true");
            error.append(icon, document.createElement("span"));
            anchorOf(group[group.length - 1]).after(error);
        }
        for (const f of group) {
            f.dataset.fieldError = error.id;
        }
    }
    error.lastElementChild.textContent = messageFor(field);
    field.setAttribute("aria-invalid", "true");
    describedBy(field, error.id, true);
    field.closest(".form-group")?.classList.add("has-error");
    return error;
}

function clear(field) {
    const error = errorOf(field);
    if (!error) return;
    const fields = Array.from(document.querySelectorAll(`[data-field-error="${error.id}"]`));
    for (const f of fields) {
        delete f.dataset.fieldError;
        f.removeAttribute("aria-invalid");
        describedBy(f, error.id, false);
    }
    error.remove();
    // The group stays in error while another of its fields misses something.
    const formGroup = field.closest(".form-group");
    if (formGroup && !formGroup.querySelector('[aria-invalid="true"]')) {
        formGroup.classList.remove("has-error");
    }
}

/*
 * A send that the browser refuses fires "invalid" on every field that misses
 * something, in order, before anything is sent. The first of them takes
 * focus once all have their sentence.
 */
document.addEventListener("invalid", (event) => {
    const field = event.target;
    event.preventDefault();
    const error = show(field);
    error.removeAttribute("role");
    if (firstInvalid) return;
    firstInvalid = { field, error };
    setTimeout(() => {
        firstInvalid.error.setAttribute("role", "alert");
        firstInvalid.field.focus();
        firstInvalid = null;
    });
}, true);

/* While the buyer types or chooses, the sentence follows the field. */
function follow(event) {
    const field = event.target;
    if (!(field instanceof HTMLElement) || !errorOf(field)) return;
    if (field.validity.valid) clear(field);
    else show(field);
}
document.addEventListener("input", follow);
document.addEventListener("change", follow);

/*
 * An amount that is the order by itself (data-amount-only) reserves as soon
 * as it is typed, before the form is sent. Zero is no order, so it empties the
 * field. An amount that is not right says so when the buyer leaves the field,
 * which keeps the focus where they went, or when the page opens with it.
 * While the buyer types, the field carries data-typing; leaving it always
 * ends in a change, also when the browser sees none (retyped as it was).
 */
document.addEventListener("input", (event) => {
    if (event.isTrusted && "amountOnly" in event.target.dataset) event.target.dataset.typing = "";
}, true);
document.addEventListener("change", (event) => {
    const field = event.target;
    if (!("amountOnly" in field.dataset)) return;
    delete field.dataset.typing;
    if (field.value !== "" && Number(field.value) === 0) field.value = "";
}, true);
document.addEventListener("focusout", (event) => {
    if ("typing" in event.target.dataset) event.target.dispatchEvent(new Event("change", { bubbles: true }));
});
for (const field of document.querySelectorAll("input[data-amount-only]")) {
    if (!field.validity.valid) show(field);
}
document.addEventListener("change", (event) => {
    const field = event.target;
    if (!(field instanceof HTMLInputElement) || !("amountOnly" in field.dataset)) return;
    if (field.validity.valid || errorOf(field)) return;
    show(field).setAttribute("role", "alert");
});
