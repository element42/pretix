/*
 * The shop's pop-ups. A link with data-dialog="<id>" opens the <dialog> with
 * that id instead of following its address; without scripts the link leads
 * to the page the pop-up stands for. A [data-close] button in the pop-up
 * closes it, and Esc closes it as every <dialog> does.
 */

document.addEventListener("click", (event) => {
    const opener = event.target.closest("[data-dialog]");
    if (opener) {
        const dialog = document.getElementById(opener.dataset.dialog);
        if (dialog instanceof HTMLDialogElement && typeof dialog.showModal === "function") {
            event.preventDefault();
            dialog.showModal();
            const field = dialog.querySelector("input:not([type=hidden])");
            if (field) field.focus();
        }
        return;
    }
    const closer = event.target.closest("dialog [data-close]");
    if (closer) closer.closest("dialog").close();
});
