/*
 * How every form of the shop is sent, once. The other scripts reach it as
 * shopTask; it is loaded first, on every page.
 *
 * pretix runs the slow steps (setting the basket, placing or cancelling an
 * order) as a task: posted with ajax=1 they answer in JSON, with the page to go
 * to once the task is done, or with a check_url to ask again until it is.
 * run() posts the form once and follows its task. Once pretix has taken the
 * post, it is never sent again: a lost connection or a busy server is asked
 * again, ever more slowly, and any other answer leaves the task to pretix's
 * own page for it. Only a post that got no answer pretix gives a task is
 * reported (TaskNotTaken), for the caller to send the ordinary way.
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

function begin(form, submitter) {
    if (sending.has(form)) return false;
    const button = submitter || form.querySelector(".btn-main");
    const notice = document.createElement("p");
    notice.className = "sending";
    notice.setAttribute("role", "status");
    if (button) {
        button.setAttribute("aria-busy", "true");
        button.after(notice);
    }
    const timer = setTimeout(() => {
        notice.textContent = document.body.dataset.messageSending || "";
    }, NOTICE_MS);
    sending.set(form, { button, notice, timer });
    return true;
}

function end(form) {
    const marks = sending.get(form);
    if (!marks) return;
    sending.delete(form);
    clearTimeout(marks.timer);
    marks.notice.remove();
    if (marks.button) marks.button.removeAttribute("aria-busy");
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
    setTimeout(() => end(form), STOPPED_MS);
});

window.addEventListener("pageshow", (event) => {
    if (event.persisted) [...sending.keys()].forEach(end);
});

window.shopTask = { run, follow, sendPlainly, begin, end };
