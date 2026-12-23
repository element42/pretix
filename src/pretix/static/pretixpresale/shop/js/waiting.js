/*
 * The waiting page (waiting.html) goes on as soon as its task is done, which
 * it asks as task.js does. Its reload every ten seconds stays, for a browser
 * without scripts and for the progress it may show.
 */

window.shopTask.follow({ check_url: location.href }).then((data) => location.replace(data.redirect));
