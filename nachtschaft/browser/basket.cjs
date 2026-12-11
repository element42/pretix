// The basket changes in place: – and + in the basket's pop-up and on the
// basket page post to cart.set in the background, and the page takes the new
// basket without leaving: the pop-up stays open, the header's count, total and
// time follow, and so do the event page's steppers. The last line's bin
// empties the basket, which closes the pop-up. The event page's steppers
// reserve as they count: each change posts the event page's form to cart.set
// in the background, and the header's basket and its pop-up appear, follow
// and go with it. A page shown again from the back button takes the basket
// as it is now.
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
        // pretix reloads a page once when it sees no CSRF cookie, which the
        // preview's plain http never shows (__Host-); the reload would take
        // the page's messages. Mark it as done.
        sessionStorage.setItem("csrfReloadPerformed", "1");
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

// An empty basket: the event page's + reserves a ticket, and the header's
// basket and its pop-up appear without a reload, the header keeping its
// height. A message the page came with (here: pretix's error for a
// basket post without products) goes once a ticket is reserved. Two quick
// presses post once more, not twice; – back to 0 empties the basket again.
async function checkStepper(context) {
    const first = await context.newPage();
    await first.goto(base);
    const token = await first.locator("input[name=csrfmiddlewaretoken]").first().inputValue();
    await first.close();
    await context.request.post(new URL("cart/add", base).href, {
        form: { csrfmiddlewaretoken: token }, headers: { Referer: base }, maxRedirects: 0,
    });
    const page = await open(context, base);
    assert.equal(await page.locator("a.basket-status").count(), 0, "the basket starts empty");
    assert.ok(await page.locator(".shop-messages .alert").count() > 0, "the page shows pretix's message");
    // The header keeps its height, so the column does not move with it.
    const height = () => page.locator(".shop-header").evaluate((h) => h.getBoundingClientRect().height);
    const before = await height();
    const stepper = page.locator(".ticket .stepper").first();
    await stepper.locator("button.plus").click();
    await waitFor(page, () => document.querySelector("a.basket-status .count")?.textContent.trim() === "1");
    assert.equal(page.posts.length, 1, "one press posted once");
    assert.equal(await height(), before, "the header keeps its height as its basket appears");
    assert.equal(await page.locator(".shop-messages .alert").count(), 0, "the message goes once a ticket is reserved");
    await stepper.locator("button.plus").click();
    await stepper.locator("button.plus").click();
    await waitFor(page, () => document.querySelector("a.basket-status .count")?.textContent.trim() === "3");
    assert.equal(page.posts.length, 2, "quick presses post together");
    await page.locator("a.basket-status").click();
    const dialog = page.locator("#cart-dialog");
    assert.equal(await dialog.evaluate((d) => d.open), true, "the new header opens the pop-up");
    assert.equal((await dialog.locator(".basket-line output").first().innerText()).trim(), "3",
        "the pop-up holds what the steppers reserved");
    await shot(page, "reserved.png");
    await dialog.locator("[data-close]").click();
    for (let i = 0; i < 3; i++) await stepper.locator("button.minus").click();
    await waitFor(page, () => document.querySelector("a.basket-status") === null);
    assert.equal(await page.locator("#cart-dialog").count(), 0, "an empty basket takes the pop-up away");
    assert.equal(await height(), before, "the header keeps its height as its basket goes");
    assert.equal(await stepper.locator("input").inputValue(), "0", "the stepper stays at 0");
    assert.equal(await page.evaluate(() => window.__submits), 0, "no form was submitted");
    assert.deepEqual(page.navigations, [], "the event page never navigates");
    await page.close();
}

// Back from another page: the browser shows the event page as it was left,
// and the page then takes the basket as it is now.
async function checkReturn(context, field) {
    const page = await open(context, base);
    assert.equal(await count(page), "2");
    const token = await page.locator("input[name=csrfmiddlewaretoken]").first().inputValue();
    const response = await context.request.post(new URL("cart/add", base).href, {
        form: { csrfmiddlewaretoken: token, [field]: "1" },
        headers: { Referer: base },
    });
    assert.ok(response.ok(), "the basket changes elsewhere");
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })));
    await waitFor(page, () => document.querySelector("a.basket-status .count")?.textContent.trim() === "3");
    assert.equal(await page.locator(`.ticket input[name="${field}"]`).inputValue(), "3", "the stepper follows");
    assert.equal(page.posts.length, 0, "taking the basket posts nothing");
    assert.deepEqual(page.navigations, [], "the event page never navigates");
    await page.close();
    // Back to two, as the other checks expect.
    const back = await context.request.post(new URL("cart/set", base).href, {
        form: { csrfmiddlewaretoken: token, [field]: "2" },
        headers: { Referer: base },
    });
    assert.ok(back.ok(), "the basket is set back");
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
            const empty = await browser.newContext({ viewport, deviceScaleFactor: 2 });
            await checkStepper(empty);
            await empty.close();
            const context = await browser.newContext({ viewport, deviceScaleFactor: 2 });
            const field = await fill(context);
            await checkReturn(context, field);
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
