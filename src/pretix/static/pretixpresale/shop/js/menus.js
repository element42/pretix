/*
 * The shop's menus: a <details data-menu> opens and closes without
 * JavaScript; this script adds what a menu button is expected to do besides.
 * Escape closes the open menu and puts focus back on its button, a press
 * outside the menu closes it, and opening one menu closes the others.
 * The pattern follows the ActionMenu component of the XYZA framework.
 */

const openMenus = () => document.querySelectorAll("details[data-menu][open]");

document.addEventListener("toggle", (event) => {
    const menu = event.target;
    if (!(menu instanceof HTMLDetailsElement) || !menu.matches("[data-menu]") || !menu.open) return;
    for (const other of openMenus()) {
        if (other !== menu) other.open = false;
    }
}, true);

document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    for (const menu of openMenus()) {
        menu.open = false;
        menu.querySelector("summary").focus();
    }
});

document.addEventListener("click", (event) => {
    for (const menu of openMenus()) {
        if (!menu.contains(event.target)) menu.open = false;
    }
});
