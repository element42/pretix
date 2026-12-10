/*
 * Shows a question only while it applies, as pretix's questions.js and
 * main.js do on the legacy frame:
 *
 * - data-question-dependency (with data-question-dependency-values): a
 *   question that depends on another's answer. Its field's group is hidden
 *   (dependency-hidden) while the answer is not among the values, or while
 *   the question it depends on is hidden itself, and its required fields are
 *   not required meanwhile (required-hidden). A group the server refused
 *   stays shown.
 * - data-display-dependency: a selector; the field's group (or the element,
 *   for a div) shows while that field is checked or has a value. The invoice
 *   address shows its company fields this way for a business.
 * - data-required-if: a selector; the field is required while every field it
 *   names is checked or has a value.
 *
 * Without this script every question shows, and the server checks only those
 * that apply.
 */

function group(el) {
    return el.closest(".shop-field") || el.closest(".form-group");
}

function isHidden(el) {
    const g = group(el);
    return !!g && g.classList.contains("dependency-hidden");
}

function isOn(el) {
    return el.type === "checkbox" || el.type === "radio" ? el.checked : !!el.value;
}

function named(root, selector, name) {
    return [...root.querySelectorAll(`${selector}[name="${CSS.escape(name)}"]`)];
}

function shouldShow(el, seen = new Set()) {
    if (!el.dataset.questionDependency) return true;
    if (seen.has(el)) return false;
    seen.add(el);
    // pretix's names are "<prefix>-question_<id>": the parent shares the prefix.
    const name = el.name.split("_")[0] + "_" + el.dataset.questionDependency;
    let values;
    try {
        values = JSON.parse(el.dataset.questionDependencyValues || "[]");
    } catch {
        return true;
    }
    const root = el.form || document;
    const [select] = named(root, "select", name);
    if (select) {
        return !isHidden(select) && shouldShow(select, seen) && values.includes(select.value);
    }
    const boxes = named(root, "input[type=checkbox]", name);
    if (!boxes.length || isHidden(boxes[0]) || !shouldShow(boxes[0], seen)) return false;
    if (values.includes("True") || values.includes("False")) {
        const checked = boxes[0].checked;
        return (values.includes("True") && checked) || (values.includes("False") && !checked);
    }
    return boxes.some((box) => box.checked && values.includes(box.value));
}

function toggleQuestions() {
    let changed = false;
    for (const el of document.querySelectorAll("[data-question-dependency]")) {
        const g = group(el);
        if (!g) continue;
        const shown = !g.classList.contains("dependency-hidden");
        const should = shouldShow(el);
        if (should && !shown) {
            g.classList.remove("dependency-hidden");
            for (const field of g.querySelectorAll(".required-hidden")) {
                field.required = true;
                field.classList.remove("required-hidden");
            }
            changed = true;
        } else if (!should && shown) {
            if (g.classList.contains("has-error") || g.querySelector(".has-error")) continue;
            g.classList.add("dependency-hidden");
            for (const field of g.querySelectorAll("input[required], select[required], textarea[required]")) {
                field.required = false;
                field.classList.add("required-hidden");
            }
            changed = true;
        }
    }
    return changed;
}

function toggleDisplay() {
    for (const el of document.querySelectorAll("[data-display-dependency]")) {
        const dependency = document.querySelector(el.dataset.displayDependency);
        if (!dependency) continue;
        const target = el.tagName === "DIV" ? el : group(el);
        if (target) target.classList.toggle("display-hidden", !isOn(dependency));
    }
}

function toggleRequired() {
    for (const el of document.querySelectorAll("[data-required-if]")) {
        if (el.hasAttribute("data-no-required-attr")) continue;
        el.required = [...document.querySelectorAll(el.dataset.requiredIf)].every(isOn);
    }
}

function update() {
    // A question may depend on one further down the page: go again until
    // nothing changes.
    for (let pass = 0; pass < 10 && toggleQuestions(); pass++);
    toggleDisplay();
    toggleRequired();
}

update();
document.addEventListener("change", update);
document.addEventListener("input", update);
