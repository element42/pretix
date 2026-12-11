/*
 * The basket's time left. Each <time data-expires="<seconds>"> counts down
 * from the seconds left when the page was made, shown as m:ss, so the
 * buyer's clock does not matter. At zero it stays at 0:00 and gets the class
 * "expired". A <time> that comes later (basket.js swaps in the changed
 * basket's) counts from when it is first seen.
 *
 * Once a time has been at zero for a moment, the server has released the
 * basket: the page fires one cancelable "basket-expired" event on the
 * document and, unless a listener cancels it, loads itself again. The shop
 * page then shows the basket empty and a checkout step sends the buyer back
 * to it, both with a warning. A page that is already submitting a form is
 * left to finish: the server checks then whether the tickets are still free.
 */

const GRACE = 2000;
const started = new WeakMap();
let expiredSince = null;
let reloaded = false;
let submitting = false;

// On the window, after the bubble: a submit that basket.js, asynctask.js or
// forms.js took over is cancelled by then, and only a real one counts.
window.addEventListener("submit", (event) => {
    if (!event.defaultPrevented) submitting = true;
});

function show(time) {
    if (!started.has(time)) started.set(time, performance.now());
    const total = Number(time.dataset.expires);
    const left = Math.max(0, Math.round(total - (performance.now() - started.get(time)) / 1000));
    const text = Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
    if (time.textContent !== text) time.textContent = text;
    time.classList.toggle("expired", left === 0);
    return left;
}

function release() {
    reloaded = true;
    if (submitting) return;
    const event = new CustomEvent("basket-expired", { cancelable: true });
    if (document.dispatchEvent(event)) location.replace(location.href);
}

function tick() {
    let expired = false;
    for (const time of document.querySelectorAll("time[data-expires]")) {
        if (show(time) === 0) expired = true;
    }
    if (!expired) {
        expiredSince = null;
    } else if (expiredSince === null) {
        expiredSince = performance.now();
    } else if (!reloaded && performance.now() - expiredSince >= GRACE) {
        release();
    }
    setTimeout(tick, 1000);
}

tick();
