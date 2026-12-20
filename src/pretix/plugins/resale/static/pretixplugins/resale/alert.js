/*
 * The resale page's alert pop-up. The server opens it (the open attribute)
 * for ?alert=1, a post with errors and the done state, so it shows as a
 * panel in the page without scripts; here it becomes a modal pop-up, as
 * dialog.js opens it from the "Create alert" button.
 */

for (const dialog of document.querySelectorAll("dialog.sheet[open]")) {
    if (typeof dialog.showModal === "function") {
        dialog.close();
        dialog.showModal();
    }
}
