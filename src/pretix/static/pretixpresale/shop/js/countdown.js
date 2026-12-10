/*
 * The basket's time left. Each <time data-expires="<seconds>"> counts down
 * from the seconds left when the page was made, shown as m:ss, so the
 * buyer's clock does not matter. At zero it stays at 0:00 and gets the class
 * "expired"; the basket's lines are then no longer reserved. A <time> that
 * comes later (basket.js swaps in the changed basket's) counts from when it is
 * first seen.
 */

const started = new WeakMap();

function show(time) {
    if (!started.has(time)) started.set(time, performance.now());
    const total = Number(time.dataset.expires);
    const left = Math.max(0, Math.round(total - (performance.now() - started.get(time)) / 1000));
    const text = Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
    if (time.textContent !== text) time.textContent = text;
    time.classList.toggle("expired", left === 0);
    return left;
}

function tick() {
    for (const time of document.querySelectorAll("time[data-expires]")) show(time);
    setTimeout(tick, 1000);
}

tick();
