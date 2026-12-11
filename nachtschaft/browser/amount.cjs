// A price the buyer chooses: the event page's amount field starts empty, with
// the lowest price as its placeholder, and shows no spin buttons, as the
// steppers do not. An amount typed while the row counts nothing reserves
// nothing: the page stays as it is, without a message. Once the row counts
// a ticket, a changed amount reserves it at that amount in the background.
// Run through nachtschaft/browser-check.sh against a running preview whose
// event has a product with a free price:
// CHECK=amount nachtschaft/browser-check.sh <event URL>.
//
// The page never submits a form or navigates (PROCESS-6): every submit is
// cancelled and counted, a navigation after the first load fails the check,
// and the only requests but GET it may make are basket.js's background posts
// to cart.set; every other one is aborted.
const { chromium } = require("@playwright/test");
const assert = require("node:assert/strict");

const base = process.argv[2];

const settle = (page) => page.waitForTimeout(1000);
async function until(predicate, what) {
    for (let i = 0; i < 100; i++) {
        if (predicate()) return;
        await new Promise((resolve) => setTimeout(resolve, 100));
    }
    assert.fail(what);
}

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
        const posts = [];
        await page.route("**/*", (route) => {
            const request = route.request();
            if (request.method() === "GET") return route.continue();
            posts.push(request.url());
            const background = request.resourceType() === "fetch" && !request.isNavigationRequest();
            if (background && new URL(request.url()).pathname.endsWith("/cart/set")) return route.continue();
            return route.abort();
        });
        await page.goto(base, { waitUntil: "load" });
        const navigations = [];
        page.on("framenavigated", (frame) => {
            if (frame === page.mainFrame()) navigations.push(frame.url());
        });

        const amount = page.locator(".amount input").first();
        assert.equal(await amount.count(), 1, "the event offers a product with a free price");
        const value = await amount.inputValue();
        const placeholder = await amount.getAttribute("placeholder");
        const lowest = await amount.getAttribute("min");
        // getComputedStyle does not reach the spin buttons: look for the
        // shop's rules that hide them and match this field.
        const hidden = await amount.evaluate((input) => {
            const found = new Set();
            const walk = (rules) => {
                for (const rule of rules) {
                    if (rule.cssRules) walk(rule.cssRules);
                    if (!rule.selectorText || rule.style.getPropertyValue("appearance") !== "none") continue;
                    for (const selector of rule.selectorText.split(",")) {
                        const match = selector.trim().match(/^(.*)::(-webkit-(?:inner|outer)-spin-button)$/);
                        if (match && input.matches(match[1])) found.add(match[2]);
                    }
                }
            };
            for (const sheet of document.styleSheets) walk(sheet.cssRules);
            return [...found].sort();
        });
        assert.deepEqual(hidden, ["-webkit-inner-spin-button", "-webkit-outer-spin-button"],
            "the amount has no spin buttons");
        assert.equal(value, "", "the amount starts empty");
        assert.equal(placeholder, lowest, "the placeholder is the lowest price");

        // An amount without a count reserves nothing.
        await amount.fill("5");
        await amount.press("Tab");
        await settle(page);
        assert.deepEqual(posts, [], "an amount without a count posts nothing");
        assert.equal(await page.locator(".shop-messages .alert, .shop-messages [role=alert]").count(), 0,
            "no message appears");

        // With a count, a changed amount reserves in the background.
        const row = page.locator("article.ticket", { has: amount });
        await row.locator(".stepper button.plus").click();
        await until(() => posts.length === 1, "the count reserves once");
        await page.waitForFunction(() => !document.querySelector("form[aria-busy]"), null, { timeout: 10000 });
        await amount.fill("7");
        await amount.press("Tab");
        await until(() => posts.length === 2, "the changed amount reserves once");
        await page.waitForFunction(() => !document.querySelector("form[aria-busy]"), null, { timeout: 10000 });
        await settle(page);
        assert.equal(posts.length, 2, "nothing more is posted");
        const kept = await page.evaluate(async () => {
            const response = await fetch(location.href);
            const doc = new DOMParser().parseFromString(await response.text(), "text/html");
            return doc.querySelector(".amount input").value;
        });
        assert.equal(kept, "7.00", "the basket holds the changed amount");

        assert.equal(await page.evaluate(() => window.__submits), 0);
        assert.deepEqual(navigations, [], "the page never navigates");
        await context.close();
        console.log("amount: all checks passed");
    } finally {
        await browser.close();
    }
})().catch((error) => {
    console.error(error);
    process.exit(1);
});
