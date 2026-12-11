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
 * could not be sent here, it is sent the ordinary way. An opened fold in the
 * swapped-in page (the pay page's basket) stays open, and the messages the
 * page came with go, as they were about the basket as it was.
 *
 * The event page's form (data-live-basket) reserves as its steppers count:
 * shortly after the last change, the whole form is sent to cart.set in the
 * background, coming back to the event page, and the header's basket and its
 * pop-up appear, follow or go. A free price's amount reserves the same way,
 * but only once its row counts a ticket: an amount alone is no order, and
 * pretix would refuse it. A change made while one is being sent is sent
 * after it. A change pretix refuses goes to the event page, which shows its
 * message. The form's main button still sends it on to the checkout.
 *
 * A page shown again from the browser's history (the back button) takes the
 * basket as it is now: the header, the pop-up and the steppers.
 */

const POLL_MS = 500;
const SETTLE_MS = 300;
const HEADERS = { "X-Requested-With": "XMLHttpRequest" };

function wait(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
}

async function json(response) {
    if (!response.ok) throw new Error("HTTP " + response.status);
    return response.json();
}

// Posts the form with the button pressed and follows the task to its end.
async function post(form, submitter, action = form.action) {
    const body = new FormData(form);
    if (submitter && submitter.name) body.append(submitter.name, submitter.value);
    body.append("ajax", "1");
    let data = await json(await fetch(action, {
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

function children(fetched) {
    return [...fetched.childNodes].map((n) => document.importNode(n, true));
}

// The pop-up: its contents change in place while it is open; it comes with
// a basket that now has lines and goes with one that has none.
function takeDialog(doc) {
    const dialog = document.getElementById("cart-dialog");
    const fetched = doc.getElementById("cart-dialog");
    if (dialog && fetched) {
        dialog.replaceChildren(...children(fetched));
    } else if (dialog) {
        if (dialog.open) dialog.close();
        dialog.remove();
    } else if (fetched) {
        document.querySelector("main").append(document.importNode(fetched, true));
    }
}

// A fold's key: its id, else its classes.
function foldKey(details) {
    return details.id ? "#" + CSS.escape(details.id)
        : "details" + [...details.classList].map((c) => "." + CSS.escape(c)).join("");
}

// The page's column, with the folds that were open still open.
function takeMain(doc, region) {
    const open = [...region.querySelectorAll("details[open]")].map(foldKey);
    region.replaceChildren(...children(doc.querySelector("main")));
    for (const key of open) {
        const details = region.querySelector(key);
        if (details) details.open = true;
    }
}

// Set while the steppers are set from the basket, so that the events that
// follow are not taken for the buyer's.
let syncing = false;

// Takes the fetched page's basket: the header's link, the pop-up (region is
// the pop-up), the page's column (region is main), and the event page's
// steppers unless `steppers` is false. Without a region, the pop-up is taken
// as it comes.
function take(doc, region, { steppers = true } = {}) {
    // The page's messages were about the basket as it was.
    const messages = document.querySelector(".shop-messages");
    if (messages) messages.replaceChildren();
    const dialog = document.getElementById("cart-dialog");
    swap(document.querySelector(".shop-header > a.basket-status"),
        doc.querySelector(".shop-header > a.basket-status"),
        document.querySelector(".shop-header > .shop-header-main"));
    if (region && region === dialog) {
        const fetched = doc.getElementById("cart-dialog");
        if (fetched) {
            dialog.replaceChildren(...children(fetched));
        } else {
            dialog.close();
            dialog.remove();
        }
    } else if (region) {
        takeMain(doc, region);
    } else {
        takeDialog(doc);
    }
    if (!steppers) return;
    // The event page's steppers count what the basket holds.
    for (const input of document.querySelectorAll(".stepper input[type=number][name]")) {
        if (region && region.contains(input)) continue;
        const fetched = doc.querySelector(`.stepper input[type=number][name="${CSS.escape(input.name)}"]`);
        if (!fetched || fetched.value === input.value) continue;
        input.value = fetched.value;
        syncing = true;
        try {
            input.dispatchEvent(new Event("input", { bubbles: true }));
            input.dispatchEvent(new Event("change", { bubbles: true }));
        } finally {
            syncing = false;
        }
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

// The event page's form, sent in the background to set the basket and come
// back to the event page.
const live = { timer: null, sending: false, again: false };

function liveAction(form) {
    const url = new URL(form.action, location.href);
    url.searchParams.set("next", url.searchParams.get("next_error") || location.pathname);
    return url.href;
}

async function reserve(form) {
    live.sending = true;
    live.again = false;
    form.setAttribute("aria-busy", "true");
    let data;
    try {
        data = await post(form, null, liveAction(form));
        if (data.success === false) throw new Error(data.message);
        // A change made meanwhile is sent next; until then the steppers
        // keep the buyer's counts.
        const fetched = await page(data.redirect);
        take(fetched, null, { steppers: !live.again && !live.timer });
    } catch {
        location.href = (data && data.redirect) || location.href;
        return;
    } finally {
        live.sending = false;
        form.removeAttribute("aria-busy");
    }
    if (live.again) reserve(form);
}

// A stepper's count reserves; a free price's amount only with a count.
function reserves(input) {
    if (input.matches(".ticket .stepper input[type=number]")) return true;
    if (!input.matches(".ticket .amount input[type=number]")) return false;
    const count = input.closest(".ticket").querySelector(".stepper input[type=number]");
    return count !== null && Number(count.value) > 0;
}

function counted(event) {
    const form = event.target.form;
    if (syncing || !form || !form.hasAttribute("data-live-basket")) return;
    if (!reserves(event.target)) return;
    if (typeof fetch !== "function" || typeof DOMParser !== "function") return;
    clearTimeout(live.timer);
    live.timer = setTimeout(() => {
        live.timer = null;
        if (live.sending) live.again = true;
        else reserve(form);
    }, SETTLE_MS);
}

document.addEventListener("change", counted);

// Back from another page, the browser may show this one as it was left.
window.addEventListener("pageshow", async (event) => {
    if (!event.persisted || typeof fetch !== "function" || typeof DOMParser !== "function") return;
    if (!document.querySelector(".shop-header")) return;
    try {
        take(await page(location.href), null);
    } catch {
        location.reload();
    }
});

document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.closest(".basket")) return;
    const region = form.closest("#cart-dialog") || form.closest("main");
    if (!region || typeof fetch !== "function" || typeof DOMParser !== "function") return;
    event.preventDefault();
    if (region.dataset.sending) return;
    change(form, event.submitter, region);
});
