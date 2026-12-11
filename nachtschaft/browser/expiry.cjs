// The basket's time running out. At 0:00 the time gets the class "expired",
// and a moment later countdown.js fires one cancelable "basket-expired" event
// on the document; left alone, it reloads the page, which then finds the
// basket released and says so. The check shortens the page's time to one
// second and cancels the event, so the page never reloads.
// Run through nachtschaft/browser-check.sh against a running preview:
// CHECK=expiry nachtschaft/browser-check.sh <event URL>.
//
// The page never submits a form or navigates (PROCESS-6): every submit and
// every basket-expired event is cancelled and counted, a navigation after the
// first load fails the check, and every request but GET is aborted. The check
// fills the preview's basket through the request API.
const { chromium } = require("@playwright/test");
const assert = require("node:assert/strict");

const base = process.argv[2];

async function open(context, address) {
    const page = await context.newPage();
    await page.addInitScript(() => {
        sessionStorage.setItem("csrfReloadPerformed", "1");
        window.__submits = 0;
        window.__expired = [];
        window.addEventListener("submit", (event) => {
            event.preventDefault();
            window.__submits += 1;
        }, true);
        document.addEventListener("basket-expired", (event) => {
            window.__expired.push(event.cancelable);
            event.preventDefault();
        });
    });
    await page.route("**/*", (route) => route.request().method() === "GET" ? route.continue() : route.abort());
    await page.goto(address, { waitUntil: "load" });
    page.navigations = [];
    page.on("framenavigated", (frame) => {
        if (frame === page.mainFrame()) page.navigations.push(frame.url());
    });
    return page;
}

async function fill(context) {
    const page = await context.newPage();
    await page.goto(base);
    const token = await page.locator("input[name=csrfmiddlewaretoken]").first().inputValue();
    const field = await page.locator(".ticket input[type=number]").first().getAttribute("name");
    await page.close();
    const response = await context.request.post(new URL("cart/add", base).href, {
        form: { csrfmiddlewaretoken: token, [field]: "1" },
        headers: { Referer: base },
    });
    assert.ok(response.ok(), "the basket fills");
}

async function check(context, address) {
    const page = await open(context, address);
    const times = page.locator("time[data-expires]");
    assert.ok(await times.count() > 0, "the page shows the basket's time");
    await page.evaluate(() => {
        for (const time of document.querySelectorAll("time[data-expires]")) time.dataset.expires = "1";
    });
    await page.waitForFunction(() => document.querySelector("time[data-expires]").classList.contains("expired"), null, { timeout: 5000 });
    assert.equal(await times.first().innerText(), "0:00");
    assert.deepEqual(await page.evaluate(() => window.__expired), [], "no reload before the grace");
    await page.waitForFunction(() => window.__expired.length > 0, null, { timeout: 5000 });
    await page.waitForTimeout(2500);
    assert.deepEqual(await page.evaluate(() => window.__expired), [true], "one cancelable basket-expired event");
    assert.equal(await page.evaluate(() => window.__submits), 0);
    assert.deepEqual(page.navigations, [], "the page never navigates");
    await page.close();
}

(async () => {
    const browser = await chromium.launch();
    try {
        const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
        await fill(context);
        await check(context, base);
        await check(context, new URL("checkout/questions/", base).href);
        await context.close();
        console.log("expiry: all checks passed");
    } finally {
        await browser.close();
    }
})().catch((error) => {
    console.error(error);
    process.exit(1);
});
