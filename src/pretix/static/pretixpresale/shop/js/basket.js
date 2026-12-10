/*
 * Changes the basket in place. A basket line's –, + and bin are submit
 * buttons in a form that posts to the basket (cart.set or cart.remove) and
 * comes back to the page it is on. With this script the form is sent in the
 * background instead: pretix answers in JSON (ajax=1), with the page to go to
 * once its task is done, or with a check_url to ask again until it is. The
 * script then fetches that page and takes the new basket from it: the
 * header's basket link, the pop-up's contents or the basket page's column,
 * and the counts of the event page's steppers. The pop-up stays open, and
 * the focus stays on the button pressed, or on the line's other button. When
 * the basket is empty, the pop-up closes. pretix's message for a change that
 * failed is shown by going to the page instead, as is a basket that changed
 * but could not be taken in place, or a page that sends the buyer on (a
 * checkout step whose basket is now empty). Without scripts, or when the form
 * could not be sent here, it is sent the ordinary way.
 */

const POLL_MS = 500;
const HEADERS = { "X-Requested-With": "XMLHttpRequest" };

function wait(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
}

async function json(response) {
    if (!response.ok) throw new Error("HTTP " + response.status);
    return response.json();
}

// Posts the form with the button pressed and follows the task to its end.
async function post(form, submitter) {
    const body = new FormData(form);
    if (submitter && submitter.name) body.append(submitter.name, submitter.value);
    body.append("ajax", "1");
    let data = await json(await fetch(form.action, {
        method: "POST", body, credentials: "same-origin", headers: HEADERS,
    }));
    while (!data.redirect) {
        if (!data.check_url) throw new Error("no redirect");
        await wait(POLL_MS);
        const url = new URL(data.check_url, location.href);
        url.searchParams.set("ajax", "1");
        data = await json(await fetch(url, { credentials: "same-origin", headers: HEADERS }));
    }
    return data;
}

async function page(address) {
    const response = await fetch(address, { credentials: "same-origin" });
    if (!response.ok) throw new Error("HTTP " + response.status);
    // The page sent the buyer on, as a checkout step does once the basket is
    // empty: go there instead.
    if (response.redirected) throw new Error("redirected");
    return new DOMParser().parseFromString(await response.text(), "text/html");
}

// Puts the fetched element in place of the current one, adds it after
// `after` when there was none, or removes the current one when there is none.
function swap(current, fetched, after) {
    const next = fetched ? document.importNode(fetched, true) : null;
    if (current && next) current.replaceWith(next);
    else if (current) current.remove();
    else if (next && after) after.after(next);
}

function take(doc, region) {
    const dialog = document.getElementById("cart-dialog");
    swap(document.querySelector(".shop-header > a.basket-status"),
        doc.querySelector(".shop-header > a.basket-status"),
        document.querySelector(".shop-header > .shop-header-main"));
    if (region === dialog) {
        const fetched = doc.getElementById("cart-dialog");
        if (fetched) {
            dialog.replaceChildren(...[...fetched.childNodes].map((n) => document.importNode(n, true)));
        } else {
            dialog.close();
            dialog.remove();
        }
    } else {
        const fetched = doc.querySelector("main");
        region.replaceChildren(...[...fetched.childNodes].map((n) => document.importNode(n, true)));
    }
    // The event page's steppers count what the basket holds.
    for (const input of document.querySelectorAll(".stepper input[type=number][name]")) {
        if (region.contains(input)) continue;
        const fetched = doc.querySelector(`.stepper input[type=number][name="${CSS.escape(input.name)}"]`);
        if (!fetched || fetched.value === input.value) continue;
        input.value = fetched.value;
        input.dispatchEvent(new Event("input", { bubbles: true }));
        input.dispatchEvent(new Event("change", { bubbles: true }));
    }
}

// The button pressed, else the line's other button, else the pop-up's close.
function refocus(region, submitter) {
    if (!region.isConnected) return;
    const name = submitter && submitter.name ? `button[name="${CSS.escape(submitter.name)}"]` : null;
    const same = name && submitter.classList.length
        ? name + [...submitter.classList].map((c) => "." + CSS.escape(c)).join("") : null;
    const target = (same && region.querySelector(same + ":not(:disabled)"))
        || (name && region.querySelector(name + ":not(:disabled)"))
        || region.querySelector("[data-close]")
        || region;
    if (target === region) region.tabIndex = -1;
    target.focus();
}

function fallback(form, submitter) {
    if (submitter && submitter.name) {
        const carry = document.createElement("input");
        carry.type = "hidden";
        carry.name = submitter.name;
        carry.value = submitter.value;
        form.append(carry);
    }
    HTMLFormElement.prototype.submit.call(form);
}

async function change(form, submitter, region) {
    region.dataset.sending = "true";
    region.setAttribute("aria-busy", "true");
    let data;
    try {
        data = await post(form, submitter);
    } catch {
        fallback(form, submitter);
        return;
    }
    try {
        if (data.success === false) throw new Error(data.message);
        take(await page(data.redirect), region);
        refocus(region, submitter);
    } catch {
        location.href = data.redirect;
    } finally {
        delete region.dataset.sending;
        region.removeAttribute("aria-busy");
    }
}

document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.closest(".basket")) return;
    const region = form.closest("#cart-dialog") || form.closest("main");
    if (!region || typeof fetch !== "function" || typeof DOMParser !== "function") return;
    event.preventDefault();
    if (region.dataset.sending) return;
    change(form, event.submitter, region);
});
