/*
 * How every form of the shop is sent, once. The other scripts reach it as
 * shopTask; it is loaded first, on every page.
 *
 * pretix runs the slow steps (setting the basket, placing or cancelling an
 * order) as a task: posted with ajax=1 they answer in JSON, with the page to go
 * to once the task is done, or with a check_url to ask again until it is.
 * run() posts the form once and follows its task. While it follows, a lost
 * connection or a busy server is asked again, ever more slowly, and any other
 * answer leaves the task to pretix's own page for it. A post pretix did not
 * take as a task is reported (TaskNotTaken): to send the ordinary way, or,
 * when no answer came at all (offline), to leave to the visitor, as pretix may
 * have taken it. lost() tells them so.
 *
 * begin() and end() mark a form as being sent: a second press does nothing,
 * its button shows that it is busy, and after a second a sentence says so. An
 * ordinary post gets the same marks from here, until the next page comes. They
 * go after a while in case the visitor stopped the page, and when the page is
 * shown again from the browser's history.
 */

const POLL_MS = 500;
const RETRY_MS = 1000;
const RETRY_MOST_MS = 10000;
const NOTICE_MS = 1000;
const STOPPED_MS = 15000;
const REQUEST = { credentials: "same-origin", headers: { "X-Requested-With": "XMLHttpRequest" } };

class TaskNotTaken extends Error {
    constructor(offline) {
        super("the form was not taken as a task");
        this.offline = offline;
    }
}

function wait(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
}

function withAjax(address, ajax) {
    const url = new URL(address, location.href);
    if (ajax) url.searchParams.set("ajax", "1");
    else url.searchParams.delete("ajax");
    return url.href;
}

// The task's state, asked until the server gives it.
async function ask(address) {
    for (let delay = RETRY_MS; ; delay = Math.min(delay * 2, RETRY_MOST_MS)) {
        const response = await fetch(withAjax(address, true), REQUEST).catch(() => null);
        if (response && response.ok) return response.json();
        if (response && response.status < 500 && response.status !== 429) throw new Error("HTTP " + response.status);
        await wait(delay);
    }
}

// Follows a task to its end: the answer with the page to go to.
async function follow(data) {
    while (!data.redirect) {
        const address = data.check_url;
        await wait(POLL_MS);
        try {
            data = await ask(address);
            data.check_url ??= address;
        } catch {
            location.href = withAjax(address, false);
            return new Promise(() => {});
        }
    }
    return data;
}

async function run(form, submitter, action = form.action) {
    const body = new FormData(form);
    if (submitter && submitter.name) body.append(submitter.name, submitter.value);
    body.append("ajax", "1");
    const response = await fetch(action, { ...REQUEST, method: "POST", body }).catch(() => null);
    if (!response) throw new TaskNotTaken(true);
    const data = response.ok ? await response.json().catch(() => null) : null;
    if (!data || !(data.redirect || data.check_url)) throw new TaskNotTaken(false);
    return follow(data);
}

// Sends the form the ordinary way, with the button pressed.
function sendPlainly(form, submitter) {
    if (submitter && submitter.name) {
        const carry = document.createElement("input");
        carry.type = "hidden";
        carry.name = submitter.name;
        carry.value = submitter.value;
        form.append(carry);
    }
    HTMLFormElement.prototype.submit.call(form);
}

const sending = new Map();
const notices = new WeakMap();

// The form's sentence: under its button, or under the whole line when the
// button stands in a basket line or another row, which has no room for it.
function noticeAfter(form, submitter, role) {
    notices.get(form)?.remove();
    const button = submitter || form.querySelector(".btn-main");
    const notice = document.createElement("p");
    notice.className = "sending";
    notice.setAttribute("role", role);
    notices.set(form, notice);
    if (button) (button.closest(".basket-line, .rows .row") || button).after(notice);
    return { button, notice };
}

// The numbers of the pay and confirm forms that were sent from this page. A
// basket changed in place gives the page a form with a new one.
const PLACEMENT = 'input[name="placement"]';
const placed = new Set();

function begin(form, submitter) {
    if (sending.has(form)) return false;
    const placement = form.querySelector(PLACEMENT);
    if (placement) placed.add(placement.value);
    const { button, notice } = noticeAfter(form, submitter, "status");
    if (button) button.setAttribute("aria-busy", "true");
    const timer = setTimeout(() => {
        notice.textContent = document.body.dataset.messageSending || "";
    }, NOTICE_MS);
    sending.set(form, { button, notice, timers: [timer] });
    return true;
}

function end(form) {
    const marks = sending.get(form);
    if (!marks) return;
    sending.delete(form);
    marks.timers.forEach(clearTimeout);
    marks.notice.remove();
    if (marks.button) marks.button.removeAttribute("aria-busy");
}

// No answer came to the form's post: the visitor decides whether to send it again.
function lost(form, submitter) {
    end(form);
    noticeAfter(form, submitter, "alert").notice.textContent = document.body.dataset.messageOffline || "";
}

// On the window, after the scripts that take a form over have prevented it.
window.addEventListener("submit", (event) => {
    const form = event.target;
    if (event.defaultPrevented || !(form instanceof HTMLFormElement)) return;
    if ((form.getAttribute("method") || "").toLowerCase() !== "post" || form.target === "_blank") return;
    if (!begin(form, event.submitter)) {
        event.preventDefault();
        return;
    }
    sending.get(form).timers.push(setTimeout(() => end(form), STOPPED_MS));
});

window.addEventListener("pageshow", (event) => {
    if (!event.persisted) return;
    [...sending.keys()].forEach(end);
    // Back from the payment, on the page that placed the order: it stays as it
    // was, its basket too (basket.js would renew it), and its button leads to
    // the order's payment again.
    if (placed.has(document.querySelector(PLACEMENT)?.value)) event.stopImmediatePropagation();
});

window.shopTask = { run, follow, sendPlainly, begin, end, lost };
