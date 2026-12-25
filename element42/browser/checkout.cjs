// The checkout's details and pay pages in a browser. On the details page a
// question that depends on another's answer hides until that answer is
// given, and is not required meanwhile; a field shown for a business hides
// for a private buyer. On the pay page the button says what the chosen method
// asks, and emptying the basket there goes back to the shop. Run through
// element42/browser-check.sh against a running preview:
// node checkout.cjs <event URL> [screenshot directory].
//
// The page never submits a form or navigates (PROCESS-6): every submit is
// cancelled and counted, a navigation after the first load is stopped and
// fails the check unless it is the one expected, and the page may make no
// request but GET, but for the basket's background post on the pay page. The
// check fills the basket and sends the details through the request API. The
// dependent questions are added to the details page as it is served, since
// the preview's event asks none; and, as it offers one payment method, the pay
// page gets a copy of its tile, with a fee, once loaded. A basket line changed
// on the pay page keeps the opened basket open.
const { chromium } = require("@playwright/test");
const assert = require("node:assert/strict");
const path = require("node:path");

const base = process.argv[2];
const shots = process.argv[3];

async function shot(page, name) {
    if (shots) await page.screenshot({ path: path.join(shots, "checkout-" + name), fullPage: true });
}

// A question (select); a text and a checkbox that show only for its "yes" (the
// text required); one that shows only while the checkbox is shown and checked;
// and a business radio with a company field shown only for a business,
// required then.
const INJECTED = `
<section class="form-panel" id="injected">
  <div class="form-group"><label class="control-label" for="q-parent">Parent</label>
    <select id="q-parent" name="0-question_900"><option value="">–</option><option value="yes">Yes</option><option value="no">No</option></select></div>
  <div class="form-group"><label class="control-label" for="q-child">Child</label>
    <input id="q-child" name="0-question_901" required data-question-dependency="900" data-question-dependency-values='["yes"]'></div>
  <div class="form-group"><label class="control-label" for="q-boolean">Boolean</label>
    <input type="checkbox" id="q-boolean" name="0-question_902" data-question-dependency="900" data-question-dependency-values='["yes"]'></div>
  <div class="form-group"><label class="control-label" for="q-grandchild">Grandchild</label>
    <input id="q-grandchild" name="0-question_903" required data-question-dependency="902" data-question-dependency-values='["True"]'></div>
  <div class="form-group"><label><input type="radio" name="x-is_business" value="individual" id="x-private" checked> Private</label>
    <label><input type="radio" name="x-is_business" value="business" id="x-business"> Business</label></div>
  <div class="form-group"><label class="control-label" for="x-company">Company</label>
    <input id="x-company" name="x-company" data-display-dependency="#x-business" data-required-if="#x-business"></div>
</section>`;

async function open(context, address, { rewrite, basket } = {}) {
    const page = await context.newPage();
    await page.addInitScript(() => {
        window.__submits = 0;
        window.addEventListener("submit", (event) => {
            event.preventDefault();
            window.__submits += 1;
        }, true);
    });
    // A navigation after the first load is recorded and stopped: a 204 keeps
    // the page where it is.
    page.attempts = [];
    page.posts = [];
    let loaded = false;
    await page.route("**/*", async (route) => {
        const request = route.request();
        if (loaded && request.isNavigationRequest()) {
            page.attempts.push(request.url());
            return route.fulfill({ status: 204 });
        }
        if (request.method() !== "GET") {
            const background = request.resourceType() === "fetch" && !request.isNavigationRequest();
            if (basket && background && new URL(request.url()).pathname.endsWith("/cart/set")) {
                page.posts.push(request.url());
                return route.continue();
            }
            return route.abort();
        }
        if (rewrite && request.isNavigationRequest() && request.url() === address) {
            const response = await route.fetch();
            return route.fulfill({ response, body: rewrite(await response.text()) });
        }
        return route.continue();
    });
    await page.goto(address, { waitUntil: "load" });
    loaded = true;
    page.navigations = [];
    page.on("framenavigated", (frame) => {
        if (frame === page.mainFrame()) page.navigations.push(frame.url());
    });
    return page;
}

async function fill(context) {
    const page = await context.newPage();
    await page.goto(base);
    const csrf = await page.locator("input[name=csrfmiddlewaretoken]").first().inputValue();
    const field = await page.locator(".ticket input[type=number]").first().getAttribute("name");
    await page.close();
    const response = await context.request.post(new URL("cart/add", base).href, {
        form: { csrfmiddlewaretoken: csrf, [field]: "1" },
        headers: { Referer: base },
    });
    assert.ok(response.ok(), "the basket fills");
}

const group = (page, id) => page.locator(`#${id}`).evaluate((el) => {
    const g = el.closest(".form-group");
    return { hidden: g.classList.contains("dependency-hidden") || g.classList.contains("display-hidden"),
        visible: !!(g.offsetWidth || g.offsetHeight), required: el.required };
});

async function checkDetails(context, address) {
    const page = await open(context, address, { rewrite: (html) => html.replace(/(<button class="btn-main")/, INJECTED + "$1") });
    assert.equal(await page.locator("#injected").count(), 1, "the questions are on the page");

    assert.deepEqual(await group(page, "q-child"), { hidden: true, visible: false, required: false },
        "the child hides, not required, until its parent says yes");
    assert.deepEqual(await group(page, "q-grandchild"), { hidden: true, visible: false, required: false },
        "the grandchild hides with its hidden parent");
    assert.deepEqual(await group(page, "x-company"), { hidden: true, visible: false, required: false },
        "the company hides for a private buyer");
    await shot(page, "details.png");

    await page.selectOption("#q-parent", "yes");
    assert.deepEqual(await group(page, "q-child"), { hidden: false, visible: true, required: true },
        "yes shows the child, required again");
    assert.equal(await page.locator("#q-child").evaluate((el) => el.validity.valueMissing), true,
        "the empty child keeps the form from going on");
    assert.deepEqual(await group(page, "q-grandchild"), { hidden: true, visible: false, required: false },
        "the grandchild waits for the checkbox");
    await page.fill("#q-child", "x");
    await page.check("#q-boolean");
    assert.deepEqual(await group(page, "q-grandchild"), { hidden: false, visible: true, required: true },
        "the checkbox shows the grandchild");

    await page.selectOption("#q-parent", "no");
    assert.equal((await group(page, "q-child")).hidden, true, "no hides the child again");
    assert.deepEqual(await group(page, "q-grandchild"), { hidden: true, visible: false, required: false },
        "the grandchild hides with the checkbox, though that is still checked");

    await page.check("#x-business");
    assert.deepEqual(await group(page, "x-company"), { hidden: false, visible: true, required: true },
        "a business shows the company, required");
    await page.check("#x-private");
    assert.deepEqual(await group(page, "x-company"), { hidden: true, visible: false, required: false },
        "a private buyer hides it again");

    assert.equal(await page.evaluate(() => window.__submits), 0, "nothing was submitted");
    assert.deepEqual(page.navigations, [], "the details page never navigates");
    await page.close();
}

// The details page's own fields with an address filled in, sent through the
// request API.
async function sendDetails(context, address) {
    const page = await open(context, address);
    const fields = await page.evaluate(() => {
        const form = document.querySelector("form.page-form");
        for (const el of form.querySelectorAll("input[type=email]")) el.value = "buyer@example.org";
        for (const el of form.querySelectorAll("input[required]:not([type=email]):not([type=checkbox]):not([type=radio])")) {
            if (!el.value) el.value = "Buyer";
        }
        for (const el of form.querySelectorAll("select[required]")) {
            if (!el.value && el.options.length > 1) el.value = el.options[1].value;
        }
        for (const el of form.querySelectorAll("input[type=checkbox][required]")) el.checked = true;
        return [...new FormData(form)].filter(([, v]) => typeof v === "string");
    });
    await page.close();
    const multipart = {};
    for (const [k, v] of fields) multipart[k] = v;
    const response = await context.request.post(address, { multipart, headers: { Referer: address }, maxRedirects: 0 });
    assert.equal(response.status(), 302, "the details are taken");
    return new URL(response.headers().location, address).href;
}

async function checkPay(context, address) {
    const page = await open(context, address);
    const radios = page.locator('input[name="payment"]');
    assert.ok(await radios.count() >= 1, "the event offers a method");
    await page.locator(".pay-option").first().evaluate((option) => {
        const copy = option.cloneNode(true);
        const radio = copy.querySelector("input");
        radio.value = "other";
        radio.checked = false;
        radio.dataset.payLabel = "Pay €99.99";
        copy.querySelector(".name").textContent = "Other";
        option.after(copy);
    });
    const n = await radios.count();
    const button = page.locator("form.page-form button.btn-main");
    for (let i = 0; i < n; i++) {
        const label = await radios.nth(i).getAttribute("data-pay-label");
        await page.locator("label.pay-tile").nth(i).click();
        assert.equal(await radios.nth(i).isChecked(), true, "a tile checks its method");
        assert.equal((await button.innerText()).trim(), label, "the button says what the method asks");
        if (i === 0) await shot(page, "pay.png");
    }
    const shownForms = await page.locator(".pay-form").evaluateAll((forms) => forms.filter((f) => f.offsetHeight).length);
    assert.ok(shownForms <= 1, "only the chosen method's form shows");
    assert.equal(await page.evaluate(() => window.__submits), 0, "nothing was submitted");
    assert.deepEqual(page.navigations, [], "the pay page never navigates");
    await page.close();
}

// A basket line's + and – on the pay page change it in place, and the
// opened basket stays open.
async function checkFold(context, address) {
    const page = await open(context, address, { basket: true });
    const fold = page.locator("details.basket-fold");
    await fold.locator("> summary").click();
    const output = () => page.evaluate(() => document.querySelector("details.basket-fold .basket-line output")?.textContent.trim());
    assert.equal(await output(), "1");
    await page.locator("details.basket-fold .basket-line button.plus").first().click();
    await page.waitForFunction(() => document.querySelector("details.basket-fold .basket-line output")?.textContent.trim() === "2",
        null, { timeout: 10000 });
    assert.equal(await page.locator("details.basket-fold").evaluate((d) => d.open), true, "the basket stays open after +");
    await page.locator("details.basket-fold .basket-line button:not(.plus)").first().click();
    await page.waitForFunction(() => document.querySelector("details.basket-fold .basket-line output")?.textContent.trim() === "1",
        null, { timeout: 10000 });
    assert.equal(await page.locator("details.basket-fold").evaluate((d) => d.open), true, "the basket stays open after –");
    assert.equal(page.posts.length, 2, "each press posted once, in the background");
    assert.deepEqual(page.attempts, [], "the pay page never navigates");
    await page.close();
}

// The basket's last bin on the pay page empties it, and the pay page then
// sends the buyer back to the shop: basket.js goes there instead of taking
// the shop's page into the pay page. The navigation it starts is stopped.
async function checkEmptied(context, address) {
    const page = await open(context, address, { basket: true });
    // The shop's page, as basket.js fetches it after the redirect, with a main
    // that would show if it were taken in.
    await page.route((url) => url.pathname === new URL(base).pathname, (route) =>
        route.request().resourceType() === "fetch"
            ? route.fulfill({ contentType: "text/html", body: "<main><p>The shop</p></main>" })
            : route.fallback());
    await page.evaluate(() => { window.__title = document.querySelector("main .page-title"); });
    await page.locator("details.basket-fold > summary").click();
    await page.locator("details.basket-fold button.trash").first().click();
    await page.waitForFunction(() => !document.querySelector("[aria-busy=true]"), null, { timeout: 10000 });
    // The bin's submit is basket.js's to send: it posted in the background,
    // and a form sent the ordinary way would show among the navigations.
    assert.equal(page.posts.length, 1, "the bin posted once, in the background");
    // The browser reports the navigation a moment after the page starts it.
    for (let i = 0; i < 100 && !page.attempts.length; i++) await page.waitForTimeout(50);
    assert.deepEqual(page.attempts.map((u) => new URL(u).pathname), [new URL(address).pathname],
        "basket.js goes to the page it was sent to");
    assert.equal(await page.evaluate(() => document.contains(window.__title)), true,
        "the pay page stays as it is: the shop's page is not taken in");
    await page.close();
}

(async () => {
    // A page served through route.fulfill has no address space, so Chromium
    // would block its scripts and styles from the preview's private address.
    const browser = await chromium.launch({
        args: ["--disable-features=BlockInsecurePrivateNetworkRequests,PrivateNetworkAccessSendPreflights,LocalNetworkAccessChecks"],
    });
    try {
        const context = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2 });
        await fill(context);
        const details = new URL("checkout/questions/", base).href;
        await checkDetails(context, details);
        const next = await sendDetails(context, details);
        assert.match(next, /checkout\/payment\/$/, "the details lead to the pay page");
        await checkPay(context, next);
        await checkFold(context, next);
        await checkEmptied(context, next);
        console.log("checkout: ok");
    } finally {
        await browser.close();
    }
})().catch((error) => {
    console.error(error);
    process.exit(1);
});
