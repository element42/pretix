// The basket changes in place: – and + in the basket's pop-up and on the
// basket page post to cart.set in the background, and the page takes the new
// basket without leaving: the pop-up stays open, the header's count, total and
// time follow, and so do the event page's steppers. The last line's bin
// empties the basket, which closes the pop-up.
// Run through nachtschaft/browser-check.sh against a running preview:
// node basket.cjs <event URL> [screenshot directory].
//
// The page never submits a form or navigates (PROCESS-6): every submit is
// cancelled and counted, a navigation after the first load fails the check,
// and the only requests but GET it may make are basket.js's background posts
// to cart.set. The check fills the preview's basket through the request API.
const { chromium } = require("@playwright/test");
const assert = require("node:assert/strict");
const path = require("node:path");

const base = process.argv[2];
const shots = process.argv[3];

async function shot(page, name) {
    if (shots) await page.screenshot({ path: path.join(shots, "basket-" + name), fullPage: true });
}

async function open(context, address) {
    const page = await context.newPage();
    await page.addInitScript(() => {
        window.__submits = 0;
        window.addEventListener("submit", (event) => {
            event.preventDefault();
            window.__submits += 1;
        }, true);
    });
    page.posts = [];
    await page.route("**/*", (route) => {
        const request = route.request();
        if (request.method() === "GET") return route.continue();
        const background = request.resourceType() === "fetch" && !request.isNavigationRequest();
        if (background && new URL(request.url()).pathname.endsWith("/cart/set")) {
            page.posts.push(request.url());
            return route.continue();
        }
        return route.abort();
    });
    await page.goto(address, { waitUntil: "load" });
    page.navigations = [];
    page.on("framenavigated", (frame) => {
        if (frame === page.mainFrame()) page.navigations.push(frame.url());
    });
    return page;
}

// Two of the event page's first ticket, through the request API.
async function fill(context) {
    const page = await context.newPage();
    await page.goto(base);
    const token = await page.locator("input[name=csrfmiddlewaretoken]").first().inputValue();
    const field = await page.locator(".ticket input[type=number]").first().getAttribute("name");
    await page.close();
    const response = await context.request.post(new URL("cart/add", base).href, {
        form: { csrfmiddlewaretoken: token, [field]: "2" },
        headers: { Referer: base },
    });
    assert.ok(response.ok(), "the basket fills");
    return field;
}

const count = (page) => page.locator("a.basket-status .count").innerText();
const total = (page) => page.locator("#cart-dialog .total-bar span").last().innerText();

async function waitFor(page, predicate, arg) {
    await page.waitForFunction(predicate, arg, { timeout: 10000 });
}

async function checkDialog(context, field) {
    const page = await open(context, base);
    const dialog = page.locator("#cart-dialog");
    const line = dialog.locator(`form:has(button[name="${field}"])`);
    const stepper = page.locator(`.ticket input[name="${field}"]`);
    assert.equal(await count(page), "2");
    assert.equal(await stepper.inputValue(), "2", "the event page's stepper starts at the basket");
    const before = await total(page);

    await page.locator("a.basket-status").click();
    assert.equal(await dialog.evaluate((d) => d.open), true, "the header opens the pop-up");

    await line.locator("button.plus").click();
    await waitFor(page, (f) => document.querySelector(`#cart-dialog form:has(button[name="${f}"]) output`)?.textContent.trim() === "3", field);
    assert.equal(await dialog.evaluate((d) => d.open), true, "the pop-up stays open after +");
    assert.equal(await count(page), "3", "the header counts 3");
    assert.notEqual(await total(page), before, "the total follows");
    assert.equal(await stepper.inputValue(), "3", "the event page's stepper follows");
    assert.equal(await page.evaluate((f) => document.activeElement?.matches(`#cart-dialog button.plus[name="${f}"]`), field), true,
        "focus stays on +");
    const time = await page.locator("a.basket-status time[data-expires]").innerText();
    assert.match(time, /^\d+:\d\d$/, "the time left shows");
    await shot(page, "plus.png");

    await line.locator("button:not(.plus)").click();
    await waitFor(page, (f) => document.querySelector(`#cart-dialog form:has(button[name="${f}"]) output`)?.textContent.trim() === "2", field);
    assert.equal(await count(page), "2", "– takes one off");
    assert.equal(await total(page), before, "the total is back");

    await line.locator("button:not(.plus)").click();
    await waitFor(page, (f) => document.querySelector(`#cart-dialog form:has(button[name="${f}"]) .trash`) !== null, field);
    assert.equal(await count(page), "1");
    await line.locator("button.trash").click();
    await waitFor(page, () => document.querySelector("a.basket-status") === null);
    assert.equal(await page.locator("#cart-dialog[open]").count(), 0, "an empty basket closes the pop-up");
    assert.equal(await stepper.inputValue(), "0", "the stepper is back at 0");
    assert.equal(page.posts.length, 4, "each press posted once");
    assert.deepEqual(page.navigations, [], "the event page never navigates");
    await shot(page, "empty.png");
    await page.close();
}

async function checkPage(context, field) {
    const page = await open(context, new URL("cart/", base).href);
    const line = page.locator(`main form:has(button[name="${field}"])`);
    await line.locator("button.plus").click();
    await waitFor(page, (f) => document.querySelector(`main form:has(button[name="${f}"]) output`)?.textContent.trim() === "3", field);
    assert.equal(await count(page), "3", "the header follows on the basket page");
    await shot(page, "page.png");
    await line.locator("button:not(.plus)").click();
    await waitFor(page, (f) => document.querySelector(`main form:has(button[name="${f}"]) output`)?.textContent.trim() === "2", field);
    assert.equal(page.posts.length, 2);
    assert.deepEqual(page.navigations, [], "the basket page never navigates");
    await page.close();
}

(async () => {
    const browser = await chromium.launch();
    try {
        for (const viewport of [{ width: 390, height: 844 }, { width: 1280, height: 900 }]) {
            const context = await browser.newContext({ viewport, deviceScaleFactor: 2 });
            const field = await fill(context);
            await checkPage(context, field);
            await checkDialog(context, field);
            await context.close();
        }
        console.log("basket: all checks passed");
    } finally {
        await browser.close();
    }
})().catch((error) => {
    console.error(error);
    process.exit(1);
});
