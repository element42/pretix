// A voucher with one use left: its page offers the products as radios
// instead of steppers. With nothing picked the form carries data-empty, which
// greys the main button and marks it aria-disabled; picking a product clears
// both (choose.js).
// Run through element42/browser-check.sh against a running preview, with a
// single-use voucher valid for every product of the event:
// CHECK=choice VOUCHER=<code> element42/browser-check.sh <event URL>.
// The same with the products taken down to one: nothing to pick, so the button
// is ready from the start.
//
// The page never submits a form or navigates (PROCESS-6): every submit is
// cancelled and counted, a navigation after the first load fails the check,
// and every request but GET is aborted.
const { chromium } = require("@playwright/test");
const assert = require("node:assert/strict");

const base = process.argv[2];
const voucher = process.env.VOUCHER || "DEMOONCE";

(async () => {
    const browser = await chromium.launch();
    try {
        const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
        const page = await context.newPage();
        await page.addInitScript(() => {
            sessionStorage.setItem("csrfReloadPerformed", "1");
            window.__submits = 0;
            window.addEventListener("submit", (event) => {
                event.preventDefault();
                window.__submits += 1;
            }, true);
        });
        await page.route("**/*", (route) => route.request().method() === "GET" ? route.continue() : route.abort());
        const address = new URL(`redeem?voucher=${encodeURIComponent(voucher)}`, base).href;
        await page.goto(address, { waitUntil: "load" });
        const navigations = [];
        page.on("framenavigated", (frame) => {
            if (frame === page.mainFrame()) navigations.push(frame.url());
        });

        const form = page.locator("form[data-cart-empty]");
        const button = form.locator(".btn-main");
        const radios = form.locator('input[type="radio"][name="_selected_item"]:not([disabled])');
        assert.ok(await radios.count() > 1, "the page offers more than one product as a radio");
        assert.equal(await form.getAttribute("data-empty"), "", "nothing picked: the form is empty");
        assert.equal(await button.getAttribute("aria-disabled"), "true");

        await radios.first().check();
        assert.equal(await form.getAttribute("data-empty"), null, "a product picked: the form is not empty");
        assert.equal(await button.getAttribute("aria-disabled"), null, "a product picked: the button is not disabled");

        await radios.nth(1).check();
        assert.equal(await form.getAttribute("data-empty"), null, "another product picked: still not empty");

        assert.equal(await page.evaluate(() => window.__submits), 0);
        assert.deepEqual(navigations, [], "the page never navigates");
        await page.close();

        // The server's page for one product: a hidden field in place of its radio.
        const single = await context.newPage();
        await single.route("**/*", async (route) => {
            if (route.request().method() !== "GET") return route.abort();
            if (route.request().url() !== address) return route.continue();
            const response = await route.fetch();
            let first = true;
            const body = (await response.text()).replace(/<input type="radio" class="choice"[^>]*>/g, (radio) => {
                if (!first) return "";
                first = false;
                return `<input type="hidden" name="_selected_item" value="${/value="([^"]*)"/.exec(radio)[1]}">`;
            });
            return route.fulfill({ response, body });
        });
        await single.goto(address, { waitUntil: "load" });
        const only = single.locator("form[data-cart-empty]");
        assert.equal(await only.locator('input[type="hidden"][name="_selected_item"]').count(), 1);
        assert.equal(await only.getAttribute("data-empty"), null, "one product: the form is not empty");
        assert.equal(await only.locator(".btn-main").getAttribute("aria-disabled"), null, "one product: the button is ready");
        await context.close();
        console.log("choice: all checks passed");
    } finally {
        await browser.close();
    }
})().catch((error) => {
    console.error(error);
    process.exit(1);
});
