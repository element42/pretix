// Every page of the shop in a browser, at 390 and 1280 pixels wide: a
// screenshot of each for review, an accessibility check (axe-core, no serious
// or critical violation), and the page again without JavaScript, where its
// main form and submit button are there and nothing that shows with scripts
// is hidden without them. Run through nachtschaft/browser-check.sh with
// CHECK=check against a running preview of the plugin's demo:
// node check.cjs <organiser URL> [screenshot directory].
//
// Pages are reached only by address (PROCESS-6): a submit is cancelled and
// counted, a navigation after the first load is stopped and fails the check,
// and the page may make no request but GET. The basket behind the basket,
// details and pay pages is filled, and the details sent, through the request
// API; the order pages are the demo's orders, found by their codes.
const { chromium } = require("@playwright/test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const base = process.argv[2];
const shots = process.argv[3] || path.join(__dirname, "shots");
const AXE = fs.readFileSync(require.resolve("axe-core/axe.min.js"), "utf8");
const WIDTHS = [{ width: 390, height: 844, scale: 2 }, { width: 1280, height: 800, scale: 1 }];
const FAIL_IMPACTS = new Set(["serious", "critical"]);

// A form's submit button the page must offer without scripts, by selector.
const EVENT_FORM = "#btn-add-to-cart";
const PAGE_FORM = "form.page-form button[type=submit]";

function pages(orders) {
    const order = (code) => {
        const found = orders[code];
        assert.ok(found, `the demo has order ${code}`);
        return found;
    };
    return [
        { name: "organiser", url: "" },
        { name: "event-before", url: "before/", submit: EVENT_FORM },
        { name: "event-headstart", url: "headstart/", submit: EVENT_FORM },
        { name: "event-open", url: "open/", submit: EVENT_FORM },
        { name: "voucher", url: "headstart/redeem?voucher=DEMOLINK4", submit: EVENT_FORM },
        { name: "waitinglist", url: "headstart/waitinglist?item=9", submit: "form[action*=waitinglist] button[type=submit]" },
        { name: "basket", url: "open/cart/", basket: true },
        { name: "details", url: "open/checkout/questions/", basket: true, submit: PAGE_FORM },
        { name: "pay", url: "open/checkout/payment/", basket: true, submit: "form button[type=submit].btn-main" },
        { name: "order-paid", url: order("DEMPA") },
        { name: "order-pending", url: order("DEMPN") },
        { name: "order-change-payment", url: order("DEMPN") + "pay/change", submit: PAGE_FORM },
        { name: "order-expired", url: order("DEMEX") },
        { name: "order-canceled", url: order("DEMCX") },
    ];
}

// The demo's orders, by code: ORDERS=<file> holds lines of "<code> <path>",
// as the command in README.md prints them from the preview.
function readOrders() {
    const file = process.env.ORDERS;
    assert.ok(file, "ORDERS names the file with the demo's order links");
    const orders = {};
    for (const line of fs.readFileSync(file, "utf8").split("\n")) {
        const match = line.match(/^(DEM\w+)\s.*?(\/\S+\/order\/\S+\/)$/);
        if (match) orders[match[1]] = match[2].replace(/^\/[^/]+\//, "");
    }
    return orders;
}

async function guarded(context, address) {
    const page = await context.newPage();
    await page.addInitScript(() => {
        window.addEventListener("submit", (event) => {
            event.preventDefault();
            document.documentElement.dataset.submits = String(Number(document.documentElement.dataset.submits || 0) + 1);
        }, true);
    });
    page.attempts = [];
    let loaded = false;
    await page.route("**/*", async (route) => {
        const request = route.request();
        if (loaded && request.isNavigationRequest()) {
            page.attempts.push(request.url());
            return route.fulfill({ status: 204 });
        }
        if (request.method() !== "GET") {
            page.attempts.push(request.method() + " " + request.url());
            return route.abort();
        }
        return route.continue();
    });
    const response = await page.goto(address, { waitUntil: "load" });
    loaded = true;
    assert.equal(response.status(), 200, `${address} answers`);
    assert.equal(page.url(), address, `${address} stays where it is`);
    return page;
}

// The basket's ticket, the details sent: the request API, as a buyer's
// browser would post them.
async function fillBasket(context) {
    const shop = new URL("open/", base).href;
    const page = await guarded(context, shop);
    const csrf = await page.locator("input[name=csrfmiddlewaretoken]").first().inputValue();
    const field = await page.locator(".ticket .stepper input[type=number]").first().getAttribute("name");
    await page.close();
    let response = await context.request.post(new URL("cart/add", shop).href, {
        form: { csrfmiddlewaretoken: csrf, [field]: "1" },
        headers: { Referer: shop },
    });
    assert.ok(response.ok(), "the basket fills");

    const details = new URL("checkout/questions/", shop).href;
    const form = await guarded(context, details);
    const fields = await form.evaluate(() => {
        const el = document.querySelector("form.page-form");
        for (const input of el.querySelectorAll("input[type=email]")) input.value = "buyer@example.org";
        for (const input of el.querySelectorAll("input[required]:not([type=email]):not([type=checkbox]):not([type=radio])")) {
            if (!input.value) input.value = "Buyer";
        }
        for (const input of el.querySelectorAll("input[type=checkbox][required]")) input.checked = true;
        return [...new FormData(el)].filter(([, v]) => typeof v === "string");
    });
    await form.close();
    response = await context.request.post(details, {
        multipart: Object.fromEntries(fields), headers: { Referer: details }, maxRedirects: 0,
    });
    assert.equal(response.status(), 302, "the details are taken");
}

// Every control's key and whether it shows: tag, name, id and text, so the
// page with and without scripts can be compared control by control.
function controls(page) {
    return page.evaluate(() => {
        const out = {};
        const selector = "main a[href], main button, main input:not([type=hidden]), main select, main textarea";
        for (const el of document.querySelectorAll(selector)) {
            const first = [el.tagName, el.name || "", el.id || "", el.getAttribute("href") || "", el.value || "",
                el.getAttribute("aria-label") || "",
                (el.textContent || "").trim().replace(/\s+/g, " ").slice(0, 40)].join("|");
            // Alike controls (icon buttons) are told apart by their order.
            let key = first;
            for (let n = 2; key in out; n++) key = `${first}#${n}`;
            const style = getComputedStyle(el);
            const shown = !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length)
                && style.visibility !== "hidden";
            // A control that only works with scripts (copying) is served
            // hidden and shown by its script.
            out[key] = { shown, scriptOnly: el.hasAttribute("data-copy") };
        }
        return out;
    });
}

async function axe(page) {
    await page.evaluate(AXE);
    const result = await page.evaluate(() => window.axe.run(document, { resultTypes: ["violations"] }));
    return result.violations.filter((v) => FAIL_IMPACTS.has(v.impact));
}

async function checkPage(browser, state, spec) {
    const address = new URL(spec.url, base).href;
    const problems = [];
    for (const size of WIDTHS) {
        const options = { viewport: { width: size.width, height: size.height }, deviceScaleFactor: size.scale };
        const withJs = await browser.newContext({ ...options, storageState: spec.basket ? state : undefined });
        const withoutJs = await browser.newContext({ ...options, javaScriptEnabled: false,
            storageState: spec.basket ? state : undefined });
        try {
            const page = await guarded(withJs, address);
            await page.waitForTimeout(300);
            await page.screenshot({ path: path.join(shots, `${spec.name}-${size.width}.png`), fullPage: true });
            for (const v of await axe(page)) {
                problems.push(`${size.width}px axe ${v.impact} ${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
            }
            const scripted = await controls(page);
            if (page.attempts.length) problems.push(`${size.width}px left the page: ${page.attempts.join(", ")}`);
            const submits = await page.evaluate(() => document.documentElement.dataset.submits || "0");
            if (submits !== "0") problems.push(`${size.width}px submitted a form`);

            const plain = await guarded(withoutJs, address);
            await plain.screenshot({ path: path.join(shots, `${spec.name}-${size.width}-nojs.png`), fullPage: true });
            if (spec.submit) {
                const button = plain.locator(spec.submit).first();
                if (!(await button.count())) problems.push(`${size.width}px no-js: no ${spec.submit}`);
                else {
                    if (!(await button.isVisible())) problems.push(`${size.width}px no-js: ${spec.submit} hidden`);
                    if (!(await button.evaluate((b) => !!b.form))) problems.push(`${size.width}px no-js: ${spec.submit} has no form`);
                }
            }
            const bare = await controls(plain);
            for (const [key, seen] of Object.entries(scripted)) {
                if (seen.shown && !seen.scriptOnly && bare[key] && !bare[key].shown) {
                    problems.push(`${size.width}px no-js: hidden without scripts: ${key}`);
                }
            }
        } finally {
            await withJs.close();
            await withoutJs.close();
        }
    }
    return problems;
}

(async () => {
    fs.mkdirSync(shots, { recursive: true });
    // The shop is served over https, where the clipboard exists; the
    // preview's plain http address counts as secure for the same page (a
    // flag the headless shell ignores, so the full browser runs headless).
    const browser = await chromium.launch({
        channel: "chromium",
        args: [`--unsafely-treat-insecure-origin-as-secure=${new URL(base).origin}`],
    });
    let failed = 0;
    let violations = 0;
    try {
        const setup = await browser.newContext();
        await fillBasket(setup);
        const state = await setup.storageState();
        await setup.close();
        for (const spec of pages(readOrders())) {
            const problems = await checkPage(browser, state, spec);
            violations += problems.filter((p) => p.includes(" axe ")).length;
            if (problems.length) {
                failed += 1;
                console.log(`${spec.name}: FAIL\n  ` + problems.join("\n  "));
            } else {
                console.log(`${spec.name}: ok`);
            }
        }
    } finally {
        await browser.close();
    }
    console.log(`${violations} violations, ${failed} pages failed; screenshots in ${shots}`);
    process.exit(failed ? 1 : 0);
})().catch((error) => {
    console.error(error);
    process.exit(1);
});
