/*
 * Sends a data-asynctask form in the background. pretix runs such a form as a
 * task: posted with ajax=1 it answers in JSON, with a redirect once the task
 * is done, or with an async_id and a check_url to ask again until it is. The
 * page then goes to the redirect. Without scripts, or when anything goes
 * wrong here, the form is sent the ordinary way and pretix's waiting page
 * serves instead.
 */

const POLL_MS = 500;

function wait(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
}

async function json(response) {
    if (!response.ok) throw new Error("HTTP " + response.status);
    return response.json();
}

async function follow(data) {
    while (!data.redirect) {
        if (!data.check_url) throw new Error("no redirect");
        await wait(POLL_MS);
        const url = new URL(data.check_url, location.href);
        url.searchParams.set("ajax", "1");
        data = await json(await fetch(url, {
            credentials: "same-origin",
            headers: { "X-Requested-With": "XMLHttpRequest" },
        }));
    }
    location.href = data.redirect;
}

function send(form, event) {
    if (form.dataset.sending) {
        event.preventDefault();
        return;
    }
    event.preventDefault();
    form.dataset.sending = "true";
    const body = new FormData(form);
    if (event.submitter && event.submitter.name) {
        body.append(event.submitter.name, event.submitter.value);
    }
    body.append("ajax", "1");
    fetch(form.action, {
        method: "POST",
        body,
        credentials: "same-origin",
        headers: { "X-Requested-With": "XMLHttpRequest" },
    })
        .then(json)
        .then(follow)
        .catch(() => {
            delete form.dataset.sending;
            HTMLFormElement.prototype.submit.call(form);
        });
}

const forms = document.querySelectorAll("form[data-asynctask]");
forms.forEach((form) => {
    form.addEventListener("submit", (event) => send(form, event));
});

// Back from the checkout restores the page as it was left, mid-send: the
// form can be sent again.
window.addEventListener("pageshow", (event) => {
    if (event.persisted) forms.forEach((form) => delete form.dataset.sending);
});
