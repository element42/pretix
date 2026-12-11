// A price the buyer chooses: the event page's amount field starts empty, with
// the lowest price as its placeholder, and shows no spin buttons, as the
// steppers do not.
// Run through nachtschaft/browser-check.sh against a running preview whose
// event has a product with a free price:
// CHECK=amount nachtschaft/browser-check.sh <event URL>.
//
// The page never submits a form or navigates (PROCESS-6): every submit is
// cancelled and counted, a navigation after the first load fails the check,
// and every request but GET is aborted.
const { chromium } = require("@playwright/test");
const assert = require("node:assert/strict");

const base = process.argv[2];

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
