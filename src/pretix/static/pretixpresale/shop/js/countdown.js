/*
 * The basket's time left. Each <time data-expires="<seconds>"> counts down
 * from the seconds left when the page was made, shown as m:ss, so the
 * buyer's clock does not matter. At zero it stays at 0:00 and gets the class
 * "expired"; the basket's lines are then no longer reserved.
 */

const started = performance.now();

function show(time) {
    const total = Number(time.dataset.expires);
    const left = Math.max(0, Math.round(total - (performance.now() - started) / 1000));
    const text = Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
    if (time.textContent !== text) time.textContent = text;
    time.classList.toggle("expired", left === 0);
    return left;
}

function tick() {
    let running = false;
    for (const time of document.querySelectorAll("time[data-expires]")) {
        if (show(time) > 0) running = true;
    }
    if (running) setTimeout(tick, 1000);
}

tick();
