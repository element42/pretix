/*
 * The resale page's alert pop-up. The server opens it (the open attribute
 * and the class is-panel) for ?alert=1, a post with errors and the done
 * state, so it shows as a panel in the page without scripts; here it
 * becomes a modal pop-up, as dialog.js opens it from the "Create alert"
 * button. The done state shows once: when it is closed, the form (rendered
 * hidden beside it) takes its place, so "Create alert" opens the form.
 */

for (const dialog of document.querySelectorAll("dialog.sheet")) {
    const done = dialog.querySelector(".sheet-done");
    const form = dialog.querySelector(".sheet-form");
    if (done && form) {
        // The upgrade below closes and reopens the pop-up; its close event
        // arrives with the pop-up open again, and is not a real close.
        const showForm = () => {
            if (dialog.open) return;
            dialog.removeEventListener("close", showForm);
            done.remove();
            form.hidden = false;
            dialog.setAttribute("aria-labelledby", "alert-dialog-title");
        };
        dialog.addEventListener("close", showForm);
    }
    if (dialog.open && typeof dialog.showModal === "function") {
        dialog.classList.remove("is-panel");
        dialog.close();
        dialog.showModal();
    }
}
