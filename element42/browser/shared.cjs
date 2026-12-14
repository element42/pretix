// A voucher's uses are shared by its page's rows (stepper.js): with the uses
// counted by one row, no other row's + is enabled, and lowering one row frees
// the others again, without the page loading again.
// Run through element42/browser-check.sh against a running preview, with a
// voucher of four uses valid for two products or more, none of them in a cart.
// The demo makes one, DEMOLINK4 on the head start's event, the default here:
// CHECK=shared element42/browser-check.sh http://10.1.2.10:<port>/nachtschaft/headstart/
// Another voucher: VOUCHER=<code> and its event's URL.
//
// The page never submits a form or navigates (PROCESS-6): every submit is
// cancelled and counted, a navigation after the first load fails the check,
// and every request but GET is aborted, so the basket never changes.
const { chromium } = require("@playwright/test");
const assert = require("node:assert/strict");

const base = process.argv[2];
const voucher = process.env.VOUCHER || "DEMOLINK4";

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

        const form = page.locator("form[data-voucher-uses]");
        assert.equal(await form.getAttribute("data-voucher-uses"), "4", "the voucher has four uses");
        const steppers = form.locator(".stepper");
        assert.ok(await steppers.count() > 1, "the page has more than one row");
        const [first, second] = [steppers.nth(0), steppers.nth(1)];
        const value = (s) => s.locator('input[type="number"]').inputValue();

        for (let i = 0; i < 4; i++) await first.locator("button.plus").click();
        assert.equal(await value(first), "4");
        assert.ok(await first.locator("button.plus").isDisabled(), "the first row counts every use");
        assert.ok(await second.locator("button.plus").isDisabled(), "no use is left for the second row");

        await first.locator("button.minus").click();
        await first.locator("button.minus").click();
        assert.ok(await second.locator("button.plus").isEnabled(), "two uses freed: the second row adds again");
        await second.locator("button.plus").click();
        await second.locator("button.plus").click();
        assert.equal(await value(second), "2");
        assert.ok(await second.locator("button.plus").isDisabled(), "the uses are counted again");
        assert.ok(await first.locator("button.plus").isDisabled());

        await first.locator("button.minus").click();
        await first.locator("button.minus").click();
        assert.ok(await second.locator("button.plus").isEnabled(), "the first row emptied: the second adds again");

        assert.equal(await page.evaluate(() => window.__submits), 0);
        assert.deepEqual(navigations, [], "the page never navigates");
        await context.close();
        console.log("shared: all checks passed");
    } finally {
        await browser.close();
    }
})().catch((error) => {
    console.error(error);
    process.exit(1);
});
