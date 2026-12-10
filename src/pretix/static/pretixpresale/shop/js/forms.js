/*
 * The shop's form messages. When a form is sent while it still misses
 * something, the browser's own bubble is replaced by a sentence under each
 * field that misses something: a red icon and the reason, in the shop's
 * language (the words come from <body data-message-*>). The field gets a
 * dimmed red border (aria-invalid), the first such field takes focus and its
 * sentence is announced. While the buyer types, the sentence follows the
 * field and goes once the field is right.
 *
 * Errors the server returns (pretix renders them as .has-error and
 * .help-block) stay as they are: this script adds and removes only its own.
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
    if (validity.customError) return field.validationMessage;
    return words.messageInvalid;
}

/* The element the sentence goes after: the field, or the label around a choice. */
function anchorOf(field) {
    return field.closest(".checkbox, .radio, .input-group") || field;
}

/* The field's sentence, if this script has shown one. */
function errorOf(field) {
    const id = field.dataset.fieldError;
    return id ? document.getElementById(id) : null;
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
        error = group.map(errorOf).find(Boolean);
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
    const formGroup = field.closest(".form-group");
    if (formGroup && !formGroup.classList.contains("has-error")) {
        formGroup.classList.add("has-error");
        formGroup.dataset.fieldErrorClass = "";
    }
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
    const formGroup = field.closest(".form-group");
    if (formGroup && "fieldErrorClass" in formGroup.dataset) {
        formGroup.classList.remove("has-error");
        delete formGroup.dataset.fieldErrorClass;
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
