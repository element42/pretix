// A free price sold once per order: its row is an amount field alone. Empty,
// it names no amount and orders nothing; an amount typed reserves in the
// background and greys the main button no more; one under the lowest price
// says so, takes no focus and is left out of the basket, also when another
// row reserves; emptied, or removed in the basket's pop-up, it is gone.
// Run through element42/browser-check.sh against a running preview whose
// event has a free price with a maximum of one per order:
// CHECK=own-amount element42/browser-check.sh <event URL> [screenshot directory].
//
// The page never submits a form or navigates (PROCESS-6): every submit but
// the pop-up's, which basket.js sends in the background, is cancelled, and
// the only requests but GET it may make are background posts to cart.set.
const { chromium } = require("@playwright/test");
const assert = require("node:assert/strict");

const [base, shots] = process.argv.slice(2);

(async () => {
    const browser = await chromium.launch();
    try {
        const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
        const page = await context.newPage();
        await page.addInitScript(() => {
            sessionStorage.setItem("csrfReloadPerformed", "1");
            window.addEventListener("submit", (event) => {
                if (event.target.closest(".basket")) return;
                event.preventDefault();
                event.stopImmediatePropagation();
            }, true);
        });
        const posts = [];
        await page.route("**/*", (route) => {
            const request = route.request();
            if (request.method() === "GET") return route.continue();
            const background = request.resourceType() === "fetch" && !request.isNavigationRequest();
            if (!background || !new URL(request.url()).pathname.endsWith("/cart/set")) return route.abort();
            posts.push(request.url());
            return route.continue();
        });
        await page.goto(base, { waitUntil: "load" });
        const navigations = [];
        page.on("framenavigated", (frame) => {
            if (frame === page.mainFrame()) navigations.push(frame.url());
        });
        const settle = async () => {
            await page.waitForTimeout(1000);
            await page.waitForFunction(() => !document.querySelector("form[aria-busy], [data-sending]"), null, { timeout: 15000 });
            await page.waitForTimeout(300);
        };
        const held = () => page.evaluate(async () => {
            const response = await fetch(location.href);
            const doc = new DOMParser().parseFromString(await response.text(), "text/html");
            return doc.querySelector("input[data-amount-only]").value;
        });
        const shot = (name) => shots && page.screenshot({ path: `${shots}/${name}.png`, fullPage: true });

        const amount = page.locator("input[data-amount-only]");
        const row = page.locator("article.ticket", { has: amount });
        const error = row.locator(".field-error");
        const button = page.locator("#btn-add-to-cart");
        assert.equal(await amount.count(), 1, "the event has one amount alone");
        assert.equal(await row.locator("button").count(), 0, "no – or + beside it");
        assert.equal(await amount.inputValue(), "");
        assert.doesNotMatch(await row.innerText(), /\d/, "the row names no amount");
        assert.doesNotMatch(await amount.getAttribute("placeholder"), /\d/);
        assert.equal(await button.getAttribute("aria-disabled"), "true");
        await shot("empty");

        // Left empty: nothing happens.
        await amount.focus();
        await amount.press("Tab");
        await settle();
        assert.deepEqual(posts, [], "an empty amount posts nothing");

        // Too low, with an empty basket: a sentence, no post, the focus moves on.
        await amount.fill("0.5");
        await amount.press("Tab");
        await settle();
        assert.deepEqual(posts, [], "an amount too low posts nothing");
        assert.match(await error.innerText(), /1[.,]00/);
        assert.equal(await amount.evaluate((a) => a === document.activeElement), false, "the focus is free");
        await shot("too-low");

        // Another row reserves: the amount too low is left out, not raised.
        await page.locator(".stepper button.plus:enabled").first().click();
        await settle();
        assert.equal(posts.length, 1);
        assert.equal(await held(), "", "the amount too low is not in the basket");
        assert.equal(await amount.inputValue(), "0.5", "and stays to be put right");

        await amount.fill("7.5");
        await amount.press("Tab");
        await settle();
        assert.equal(await error.count(), 0, "the sentence goes");
        assert.equal(await held(), "7.50");
        await shot("typed");

        // Under the lowest price after all: the basket lets go of it.
        await amount.fill("0.2");
        await amount.press("Tab");
        await settle();
        assert.equal(await held(), "", "an amount made too low leaves the basket");

        await amount.fill("5");
        await amount.press("Tab");
        await settle();
        assert.equal(await held(), "5.00");
        await amount.fill("");
        await amount.press("Tab");
        await settle();
        assert.equal(await held(), "", "emptied, it leaves the basket");
        assert.equal(await page.locator(".shop-messages [role=alert]").count(), 0);

        // Zero is nothing: the field empties, without a sentence.
        await amount.fill("5");
        await amount.press("Tab");
        await settle();
        await amount.fill("0");
        await amount.press("Tab");
        await settle();
        assert.equal(await held(), "", "zero leaves the basket");
        assert.equal(await amount.inputValue(), "");
        assert.equal(await error.count(), 0);

        // Changed half-way and typed back: the basket holds what the field shows.
        await amount.fill("25");
        await amount.press("Tab");
        await settle();
        await amount.click();
        await amount.press("Backspace");
        await page.locator(".stepper button.plus:enabled").first().evaluate((b) => b.click());
        await settle();
        await amount.press("End");
        await amount.pressSequentially("5");
        await amount.press("Tab");
        await settle();
        assert.equal(await held(), (await amount.inputValue()) + ".00");
        await amount.fill("");
        await amount.press("Tab");
        await settle();

        // Enter keeps the focus in the field; Back must still show the basket
        // as it is. Emptied elsewhere, as the checkout can.
        await amount.fill("9");
        await amount.press("Enter");
        await settle();
        assert.equal(await held(), "9.00");
        await page.evaluate(async () => {
            const form = document.querySelector("form[data-live-basket]");
            const body = new FormData(form);
            body.set(document.querySelector("input[data-amount-only]").name, "");
            await fetch(form.action, { method: "POST", body });
        });
        assert.equal(await held(), "");
        await amount.focus();
        await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })));
        await settle();
        assert.equal(await amount.inputValue(), "", "after Back the field follows the basket");

        // Removed in the pop-up: the field empties too.
        await amount.fill("5");
        await amount.press("Tab");
        await settle();
        await page.locator(".shop-header > a.basket-status").click();
        await shot("basket");
        const name = (await row.locator(".ticket-name").textContent()).trim();
        const line = page.locator("#cart-dialog .basket-line", { hasText: name });
        assert.equal(await line.locator("button.plus").count(), 0, "one per order");
        await line.locator("button.trash").click();
        await settle();
        assert.equal(await held(), "");
        assert.equal(await amount.inputValue(), "", "the field follows the basket");

        assert.deepEqual(navigations, [], "the page never navigates");
        await context.close();
        console.log("own-amount: all checks passed");
    } finally {
        await browser.close();
    }
})().catch((error) => {
    console.error(error);
    process.exit(1);
});
