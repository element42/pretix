/*
 * Changes the basket in place. A basket line's –, + and bin are submit
 * buttons in a form that posts to the basket (cart.set or cart.remove) and
 * comes back to the page it is on. With this script the form is sent in the
 * background instead (task.js). The script then fetches that page and takes
 * the new basket from it: the header's basket link, the pop-up's contents or
 * the basket page's column, and the counts of the event page's steppers. The pop-up stays open, and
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
 * pretix would refuse it. An amount without a stepper (data-amount-only) is
 * an order by itself: it reserves once typed, goes when emptied, and one under
 * the lowest price is left out of what is sent. A change made while one is being sent is sent
 * after it. A change pretix refuses goes to the event page, which shows its
 * message; one that could not be sent stays on the page, and the main button
 * sends every count again. That button sends the form on to the checkout, once
 * a reservation under way has finished: two at once could end in either order.
 *
 * A page shown again from the browser's history (the back button) takes the
 * basket as it is now: the header, the pop-up and the steppers.
 */

const SETTLE_MS = 300;
const { run, sendPlainly, begin, end, lost } = window.shopTask;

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

// The amounts that are an order by themselves show what the basket holds,
// but not over what the buyer is typing or still has to put right. A field
// that only has the focus follows: the page came back from the history, or
// the pop-up gave the focus back.
function takeAmounts(doc, region) {
    for (const input of document.querySelectorAll("input[data-amount-only]")) {
        if (region && region.contains(input)) continue;
        if ("typing" in input.dataset || !input.validity.valid) continue;
        const fetched = doc.querySelector(`input[data-amount-only][name="${CSS.escape(input.name)}"]`);
        if (!fetched || Number(fetched.value) === Number(input.value)) continue;
        input.value = fetched.value;
        syncing = true;
        try {
            input.dispatchEvent(new Event("input", { bubbles: true }));
        } finally {
            syncing = false;
        }
    }
}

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
    takeAmounts(doc, region);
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

async function change(form, submitter, region) {
    region.dataset.sending = "true";
    region.setAttribute("aria-busy", "true");
    let data;
    try {
        data = await run(form, submitter);
    } catch (error) {
        delete region.dataset.sending;
        region.removeAttribute("aria-busy");
        if (error.offline) lost(form, submitter);
        else sendPlainly(form, submitter);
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
// onward: the main button was pressed meanwhile, with { submitter }.
const live = { timer: null, sending: false, again: false, onward: null };

function liveAction(form) {
    const url = new URL(form.action, location.href);
    url.searchParams.set("next", url.searchParams.get("next_error") || location.pathname);
    return url.href;
}

async function reserve(form) {
    live.sending = true;
    live.again = false;
    form.setAttribute("aria-busy", "true");
    try {
        const data = await run(form, null, liveAction(form));
        if (!live.onward) await show(data);
    } catch (error) {
        // Not sent, or the page is being left: the counts stay as they are.
        if (!error.offline && !live.onward) location.reload();
    } finally {
        live.sending = false;
        form.removeAttribute("aria-busy");
    }
    if (live.onward) {
        const { submitter } = live.onward;
        live.onward = null;
        end(form);
        // A click where the browser has no requestSubmit (Safari before 16).
        if (form.requestSubmit) form.requestSubmit(submitter);
        else (submitter || form.querySelector(".btn-main")).click();
    } else if (live.again) {
        reserve(form);
    }
}

// The basket as the reservation left it; the event page itself when pretix
// refused, or when its basket cannot be taken from here.
async function show(data) {
    try {
        if (data.success === false) throw new Error(data.message);
        // A change made meanwhile is sent next; until then the steppers
        // keep the buyer's counts.
        const fetched = await page(data.redirect);
        if (!live.onward) take(fetched, null, { steppers: !live.again && !live.timer });
    } catch {
        if (!live.onward) location.href = data.redirect;
    }
}

// Before asynctask.js sends the form: a reservation under way goes first.
document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.hasAttribute("data-live-basket")) return;
    clearTimeout(live.timer);
    live.timer = null;
    if (!live.sending) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (live.onward) return;
    live.onward = { submitter: event.submitter };
    begin(form, event.submitter);
}, true);

// A stepper's count reserves; a free price's amount only with a count.
// An amount that is an order by itself reserves, and when it is no order it
// is sent only while there is a basket that may hold it.
function reserves(input) {
    if (input.matches("input[data-amount-only]")) {
        return (input.validity.valid && Number(input.value) > 0) || live.sending || live.timer !== null
            || document.querySelector(".shop-header > a.basket-status") !== null;
    }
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

// Sent in the background, the form skips the browser's checks, and pretix
// raises an amount under the lowest price to that price: it is left out.
document.addEventListener("formdata", (event) => {
    for (const input of event.target.querySelectorAll("input[data-amount-only]")) {
        if (!input.validity.valid) event.formData.delete(input.name);
    }
});

// Back from another page, the browser may show this one as it was left.
window.addEventListener("pageshow", async (event) => {
    // Whatever was under way when the page was left is not coming back.
    if (event.persisted) Object.assign(live, { timer: null, sending: false, again: false, onward: null });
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
