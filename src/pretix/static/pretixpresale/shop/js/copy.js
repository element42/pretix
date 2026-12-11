/*
 * Copy buttons: a <button data-copy="text" hidden> copies its text to the
 * clipboard. They stay hidden where the browser cannot copy, and without
 * scripts. After a copy the button shows a check for a moment, and the page's
 * [data-copy-status] region says "Copied" (its data-copied) to screen readers.
 */

if (navigator.clipboard) {
    for (const button of document.querySelectorAll("button[data-copy]")) button.hidden = false;
}

document.addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-copy]");
    if (!button) return;
    try {
        await navigator.clipboard.writeText(button.dataset.copy);
    } catch {
        return;
    }
    button.classList.add("copied");
    setTimeout(() => button.classList.remove("copied"), 1500);
    const status = document.querySelector("[data-copy-status]");
    if (status) {
        status.textContent = "";
        setTimeout(() => { status.textContent = status.dataset.copied; }, 50);
    }
});
