/*
 * Sends a data-asynctask form in the background (task.js) and goes to the page
 * its task leads to. A form pretix did not take as a task is sent the ordinary
 * way, and without scripts every form is: pretix's waiting page serves then.
 * A data-asynctask-download form leads to a file, which may leave this page
 * open: its button works again right away.
 */

async function send(form, submitter) {
    let data;
    try {
        data = await window.shopTask.run(form, submitter);
    } catch (error) {
        if (error.offline) {
            window.shopTask.lost(form, submitter);
            return;
        }
        window.shopTask.end(form);
        window.shopTask.sendPlainly(form, submitter);
        return;
    }
    location.href = data.redirect;
    if (form.hasAttribute("data-asynctask-download")) window.shopTask.end(form);
}

document.querySelectorAll("form[data-asynctask]").forEach((form) => {
    form.addEventListener("submit", (event) => {
        event.preventDefault();
        if (window.shopTask.begin(form, event.submitter)) send(form, event.submitter);
    });
});
