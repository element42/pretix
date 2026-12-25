// How the shop's forms are sent (task.js, asynctask.js, basket.js,
// waiting.js, stepper.js): once, whatever the visitor presses and whatever the
// connection does. Needs no preview: the pages are fixtures, the scripts this
// checkout's own. Run it through
// CHECK=sending element42/browser-check.sh
//
// The pages never submit a form or navigate (PROCESS-6): every request is
// answered or refused here, a native submit is counted and cancelled, and a
// navigation is counted and answered with nothing, which leaves the page.
const { chromium, firefox, webkit } = require("@playwright/test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const JS = path.join(__dirname, "../../src/pretix/static/pretixpresale/shop/js");
const ORIGIN = "http://shop.test";
const json = (data) => ({ contentType: "application/json", body: JSON.stringify(data) });
const done = (redirect) => json({ ready: true, success: true, redirect });
const pending = (address) => json({ ready: false, async_id: "a", check_url: address });

function html(body, scripts) {
    return `<!doctype html><meta charset="utf-8"><body data-message-sending="Busy" data-message-offline="No answer">
        <header class="shop-header"><div class="shop-header-main"></div></header><main id="content">${body}</main>
        ${["task", ...scripts].map((s) => `<script type="module" src="/js/${s}.js"></script>`).join("")}`;
}

// Opens a fixture page at /page. answer(request) gives the answer to a
// request, null to drop the connection, or a promise of either.
async function open(browser, body, scripts, answer) {
    const page = await (await browser.newContext()).newPage();
    const log = [];
    const errors = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    let loaded = false;
    await page.route("**/*", async (route) => {
        const request = route.request();
        const url = new URL(request.url());
        const address = url.pathname + url.search;
        if (url.pathname.startsWith("/js/")) {
            return route.fulfill({ contentType: "text/javascript", body: fs.readFileSync(path.join(JS, path.basename(url.pathname))) });
        }
        if (request.isNavigationRequest()) {
            if (loaded) {
                log.push("GO " + address);
                return route.fulfill({ status: 204 });
            }
            loaded = true;
            return route.fulfill({ contentType: "text/html", body: html(body, scripts) });
        }
        log.push(request.method() + " " + address);
        const reply = await answer(request, address);
        return reply ? route.fulfill(reply) : route.abort();
    });
    await page.goto(ORIGIN + "/page");
    await page.exposeFunction("logged", (entry) => log.push(entry));
    // After the scripts' own listeners, so that it sees what they let through.
    await page.evaluate(() => {
        window.addEventListener("submit", (event) => {
            if (event.defaultPrevented) return;
            event.preventDefault();
            window.logged("SUBMIT");
        });
        HTMLFormElement.prototype.submit = () => window.logged("SUBMIT PLAINLY");
    });
    return { page, log, errors, press: (selector) => page.evaluate((s) => document.querySelector(s).click(), selector) };
}

async function until(test, what) {
    for (let i = 0; i < 200; i++) {
        if (await test()) return;
        await new Promise((r) => setTimeout(r, 50));
    }
    assert.fail("never happened: " + what);
}
const pause = (ms) => new Promise((r) => setTimeout(r, ms));

const TASK_FORM = (more = "") => `<form method="post" action="/do" data-asynctask ${more}><button class="btn-main">Go</button></form>`;
const LIVE_FORM = `<form method="post" action="/set?next=/checkout&next_error=/event" data-asynctask data-live-basket>
    <div class="ticket"><div class="stepper"><input type="number" name="item_1" value="0" min="0" max="9"></div></div>
    <button class="btn-main">Checkout</button></form>`;

const checks = {
    async "an ordinary post is sent once, and shows that it is"(browser) {
        const { page, log, press } = await open(browser, '<form method="post" action="/pay"><button class="btn-main">Pay</button></form>', [], () => null);
        await press("button");
        await press("button");
        assert.deepEqual(log, ["SUBMIT"]);
        assert.equal(await page.getAttribute("button", "aria-busy"), "true");
        await until(async () => (await page.textContent(".sending")) === "Busy", "the sentence");
        // Back from the browser's history, it can be sent again.
        await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })));
        assert.equal(await page.getAttribute("button", "aria-busy"), null);
        assert.equal(await page.locator(".sending").count(), 0);
        await press("button");
        assert.deepEqual(log, ["SUBMIT", "SUBMIT"]);
    },

    async "back from the payment, the pay page stays as it was and leads there again"(browser) {
        const back = (page) => page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })));
        const form = '<form method="post" action="/pay"><input type="hidden" name="placement" value="n"><button class="btn-main">Pay</button></form>';
        const { page, log, press } = await open(browser, form, ["basket"], () => ({ contentType: "text/html", body: "" }));
        await back(page);
        await until(() => log.includes("GET /page"), "the basket as it is now, on a page not sent");
        await press("button");
        log.length = 0;
        await back(page);
        await pause(300);
        assert.deepEqual(log, [], "the page that placed the order is not renewed");
        await press("button");
        assert.deepEqual(log, ["SUBMIT"]);
        // A form the page got since, with a number of its own, was not sent.
        log.length = 0;
        await page.evaluate(() => { document.querySelector("input[name=placement]").value = "another"; });
        await back(page);
        await until(() => log.includes("GET /page"), "the basket as it is now, for the new form");
    },

    async "a row keeps its buttons clear of the sentence"(browser) {
        const { page, press } = await open(browser, `<div class="rows"><div class="row">${TASK_FORM()}</div></div>`, ["asynctask"], () => null);
        await press("button");
        await until(() => page.locator(".row + .sending").count(), "the sentence under the row");
        assert.equal(await page.locator(".row .sending").count(), 0);
    },

    async "a lost connection asks again and never posts again"(browser) {
        const answers = [null, { status: 503, body: "" }, pending("/do?async_id=a"), done("/order")];
        const { log, press } = await open(browser, TASK_FORM(), ["asynctask"],
            (request) => (request.method() === "POST" ? pending("/do?async_id=a&ajax=1") : answers.shift()));
        await press("button");
        await press("button");
        await until(() => log.includes("GO /order"), "the order");
        assert.deepEqual(log, ["POST /do", ...Array(4).fill("GET /do?async_id=a&ajax=1"), "GO /order"]);
    },

    async "a task pretix no longer answers for goes to pretix's page"(browser) {
        const { log, press } = await open(browser, TASK_FORM(), ["asynctask"],
            (request) => (request.method() === "POST" ? pending("/do?async_id=a") : { status: 403, body: "" }));
        await press("button");
        await until(() => log.includes("GO /do?async_id=a"), "pretix's page");
        assert.equal(log.filter((l) => l.startsWith("POST") || l.startsWith("SUBMIT")).length, 1);
    },

    async "a form not taken as a task is sent the ordinary way"(browser) {
        const { log, press } = await open(browser, TASK_FORM(), ["asynctask"], () => ({ contentType: "text/html", body: "<p>Error" }));
        await press("button");
        await until(() => log.includes("SUBMIT PLAINLY"), "the ordinary post");
        assert.deepEqual(log, ["POST /do", "SUBMIT PLAINLY"]);
    },

    async "a post without an answer is left to the visitor"(browser) {
        const { page, log, press } = await open(browser, TASK_FORM(), ["asynctask"], () => null);
        await press("button");
        await until(async () => (await page.textContent(".sending")) === "No answer", "the sentence");
        await pause(300);
        assert.deepEqual(log, ["POST /do"]);
        assert.equal(await page.getAttribute("button", "aria-busy"), null);
        await press("button");
        await until(() => log.length === 2, "the second post");
    },

    async "a basket change without an answer can be made again"(browser) {
        const { page, log, press } = await open(browser,
            '<div class="basket"><div class="basket-line"><form method="post" action="/set?next=/page"><button name="item_1" value="1">-</button></form></div></div>',
            ["basket"], () => null);
        for (const n of [1, 2]) {
            await press("button");
            await until(() => log.length === n, "post " + n);
            await until(async () => (await page.locator(".sending").count()) && (await page.textContent(".sending")) === "No answer", "the sentence");
            // Under the line, not in it: there it would push the buttons over the name.
            assert.equal(await page.locator(".basket-line .sending").count(), 0);
            assert.equal(await page.locator(".basket-line + .sending").count(), 1);
        }
    },

    async "back from the history, the checkout can be pressed again"(browser) {
        const { page, log, press } = await open(browser, LIVE_FORM, ["stepper", "asynctask", "basket"], (request, address) => {
            if (address === "/page") return { contentType: "text/html", body: "" };
            if (address.includes("checkout")) return done("/checkout");
            return request.method() === "POST" ? pending("/set?async_id=a") : { status: 403, body: "" };
        });
        await press(".plus");
        await until(() => log.includes("GO /set?async_id=a"), "pretix's page");
        await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })));
        await press(".btn-main");
        await until(() => log.includes("GO /checkout"), "the checkout");
    },

    async "without requestSubmit the checkout still follows the reservation"(browser) {
        let release;
        const held = new Promise((r) => { release = r; });
        const { page, log, press } = await open(browser, LIVE_FORM, ["stepper", "asynctask", "basket"],
            async (request, address) => (address.includes("checkout") ? done("/checkout") : (await held, done("/event"))));
        await page.evaluate(() => { HTMLFormElement.prototype.requestSubmit = undefined; });
        await press(".plus");
        await until(() => log.length === 1, "the reservation");
        await press(".btn-main");
        release();
        await until(() => log.includes("GO /checkout"), "the checkout");
    },

    async "a download can be asked for again"(browser) {
        const { log, press } = await open(browser, TASK_FORM("data-asynctask-download"), ["asynctask"], () => done("/ticket.pkpass"));
        for (const n of [1, 2]) {
            await press("button");
            await until(() => log.filter((l) => l === "GO /ticket.pkpass").length === n, "download " + n);
        }
    },

    async "the checkout waits for a reservation under way"(browser) {
        let release;
        const held = new Promise((r) => { release = r; });
        const { page, log, press } = await open(browser, LIVE_FORM, ["stepper", "asynctask", "basket"],
            async (request, address) => (address.includes("checkout") ? done("/checkout") : (await held, done("/event"))));
        await press(".plus");
        await until(() => log.length === 1, "the reservation");
        await press(".btn-main");
        await press(".btn-main");
        await pause(300);
        assert.equal(log.length, 1, "the checkout was sent beside the reservation: " + log);
        assert.equal(await page.getAttribute(".btn-main", "aria-busy"), "true");
        release();
        await until(() => log.includes("GO /checkout"), "the checkout");
        assert.deepEqual(log, ["POST /set?next=%2Fevent&next_error=%2Fevent", "POST /set?next=/checkout&next_error=/event", "GO /checkout"]);
    },

    async "a reservation not yet sent goes with the checkout"(browser) {
        const { log, press } = await open(browser, LIVE_FORM, ["stepper", "asynctask", "basket"], () => done("/checkout"));
        await press(".plus");
        await press(".btn-main");
        await until(() => log.includes("GO /checkout"), "the checkout");
        await pause(500);
        assert.deepEqual(log, ["POST /set?next=/checkout&next_error=/event", "GO /checkout"]);
    },

    async "a reservation that could not be sent leaves the page and its count"(browser) {
        const { page, log, press } = await open(browser, LIVE_FORM, ["stepper", "asynctask", "basket"], () => null);
        await press(".plus");
        await until(() => log.length === 1, "the reservation");
        await pause(300);
        assert.equal(log.length, 1, String(log));
        assert.equal(await page.inputValue("input"), "1");
    },

    async "the waiting page goes on once the task is done"(browser) {
        const { log } = await open(browser, "<p>Busy</p>", ["waiting"], () => done("/order"));
        await until(() => log.includes("GO /order"), "the order");
        assert.deepEqual(log, ["GET /page?ajax=1", "GO /order"]);
    },

    async "a product's minimum is one press away"(browser) {
        const { page, press } = await open(browser,
            '<div class="stepper"><input type="number" value="0" min="0" max="5" data-least="2"></div>', ["stepper"], () => null);
        const counts = [];
        for (const button of [".plus", ".plus", ".minus", ".minus"]) {
            await press(button);
            counts.push(await page.inputValue("input"));
        }
        assert.deepEqual(counts, ["2", "3", "2", "0"]);
    },

    async "a product's variations reach its minimum together"(browser) {
        const row = (id) => `<div class="stepper" id="${id}"><input type="number" value="0" min="0" max="5" data-least="2" data-product="7"></div>`;
        const { page, press } = await open(browser, `<form>${row("s")}${row("m")}</form>`, ["stepper"], () => null);
        for (const button of ["#s .plus", "#m .plus", "#s .minus"]) await press(button);
        assert.deepEqual([await page.inputValue("#s input"), await page.inputValue("#m input")], ["1", "1"]);
    },
};

(async () => {
    let failed = 0;
    let ran = 0;
    for (const type of [chromium, firefox, webkit]) {
        let browser;
        try {
            browser = await type.launch({ timeout: 20000 });
            // A browser that starts but cannot open a page (WebKit without a display) hangs here.
            await Promise.race([browser.newPage().then((page) => page.close()), pause(20000).then(() => { throw new Error("no page"); })]);
        } catch (e) {
            console.log(`${type.name()}: not available here (${String(e).split("\n")[0].slice(0, 80)})`);
            continue;
        }
        ran += 1;
        for (const [name, check] of Object.entries(checks)) {
            try {
                await check(browser);
                console.log(`${type.name()}: ok: ${name}`);
            } catch (e) {
                failed += 1;
                console.log(`${type.name()}: FAILED: ${name}\n  ${String(e.message).slice(0, 600)}`);
            }
        }
        await browser.close();
    }
    process.exit(failed || !ran ? 1 : 0);
})();
