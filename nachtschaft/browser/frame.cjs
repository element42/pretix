// The shop frame in a browser: the form messages under a field, the muted
// button, the footer row and the language menu, on the event's resend page.
// Run through nachtschaft/browser-check.sh against a running preview:
// node frame.cjs <event URL> [screenshot directory].
//
// The page never submits a form or navigates (PROCESS-6): every submit is
// cancelled and counted, any request but GET is refused, and a navigation
// after the first load fails the check.
//
// It checks the fork's frame alone: the plugin's stylesheets (shop.css and
// the placeholder CSS) were written for the legacy frame, are not in a
// cascade layer and so override the frame's rules; the redesign's Task 16
// removes them. Until then the check leaves them out.
const { chromium } = require("@playwright/test");
const assert = require("node:assert/strict");
const path = require("node:path");

const base = process.argv[2];
const shots = process.argv[3];
const url = new URL("resend/", base).href;

async function open(browser, viewport) {
    const page = await browser.newPage({ viewport, deviceScaleFactor: 2 });
    await page.addInitScript(() => {
        window.__submits = 0;
        window.addEventListener("submit", (event) => {
            event.preventDefault();
            window.__submits += 1;
        }, true);
    });
    await page.route("**/*", (route) => {
        const request = route.request();
        const pluginStyle = /\/pretix_nachtschaft\/shop\.css|\/nachtschaft\/placeholders\.css/.test(request.url());
        return request.method() === "GET" && !pluginStyle ? route.continue() : route.abort();
    });
    await page.goto(url, { waitUntil: "load" });
    page.navigations = [];
    page.on("framenavigated", (frame) => {
        if (frame === page.mainFrame()) page.navigations.push(frame.url());
    });
    return page;
}

// An element's colour in sRGB, alpha 0 to 1. Tailwind's colours compute to
// oklab() or color-mix(), so the page paints the colour to read it back.
function colour(locator, property) {
    return locator.evaluate((element, property) => {
        const context = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
        context.fillStyle = getComputedStyle(element)[property];
        context.fillRect(0, 0, 1, 1);
        const [r, g, b, a] = context.getImageData(0, 0, 1, 1).data;
        return { r, g, b, a: a / 255 };
    }, property);
}

async function shot(page, name) {
    if (shots) await page.screenshot({ path: path.join(shots, name), fullPage: true });
}

async function checkForm(page) {
    const words = await page.evaluate(() => ({ ...document.body.dataset }));
    assert.ok(words.messageRequired && words.messageEmail, "the frame gives the form its words");
    const email = page.locator('input[name="email"]');
    const button = page.locator("form button.btn-main");
    // The button's colour, not hovered, once its transition has ended.
    const background = async () => {
        await page.mouse.move(0, 0);
        await button.evaluate((b) => Promise.all(b.getAnimations().map((a) => a.finished)));
        return colour(button, "backgroundColor");
    };

    // Muted while the address is missing.
    assert.ok((await background()).a < 0.5, "the button is muted while the form misses something");

    // Pressing it says what is missing, under the field, and sends nothing.
    await button.click();
    const error = page.locator(".form-group .field-error");
    await error.waitFor();
    assert.equal((await error.innerText()).trim(), words.messageRequired);
    assert.equal(await error.locator("i.fa-circle-exclamation").count(), 1);
    assert.equal(await email.getAttribute("aria-invalid"), "true");
    assert.ok((await email.getAttribute("aria-describedby")).split(" ").includes(await error.getAttribute("id")));
    assert.equal(await email.evaluate((e) => e === document.activeElement), true, "the field takes focus");
    const border = await colour(email, "borderTopColor");
    assert.ok(border.r > border.g + 60 && border.a < 1, "the border is a dimmed red");
    const below = await error.boundingBox();
    const field = await email.boundingBox();
    assert.ok(below.y >= field.y + field.height, "the sentence is under the field");
    assert.equal(await page.evaluate(() => window.__submits), 0);
    assert.equal(await page.locator('[role="tooltip"]').count(), 0);
    await shot(page, "missing.png");

    // While typing, the sentence follows the field, and goes once it is right.
    await email.pressSequentially("buyer");
    assert.equal((await error.innerText()).trim(), words.messageEmail);
    await email.pressSequentially("@example.org");
    assert.equal(await page.locator(".field-error").count(), 0);
    assert.equal(await email.getAttribute("aria-invalid"), null);
    assert.equal(await email.getAttribute("aria-describedby"), null);
    assert.equal((await background()).a, 1, "the button is white once the form is complete");

    // Complete, the button sends (the check cancels it).
    await button.click();
    assert.equal(await page.evaluate(() => window.__submits), 1);
}

async function checkFooter(page) {
    const row = page.locator("footer .shop-footer-row");
    const boxes = await row.evaluate((r) => Array.from(r.children, (c) => c.getBoundingClientRect().toJSON()));
    const rowBox = await row.boundingBox();
    const tops = boxes.map((b) => b.top);
    assert.ok(Math.max(...tops) - Math.min(...tops) < 8, `the footer is one row (tops ${tops})`);
    const left = Math.min(...boxes.map((b) => b.left)) - rowBox.x;
    const right = rowBox.x + rowBox.width - Math.max(...boxes.map((b) => b.right));
    assert.ok(Math.abs(left - right) < 2, `the footer row is centred (${left} | ${right})`);
}

async function checkMenu(page) {
    const menu = page.locator("details.language-menu");
    const summary = menu.locator("summary");
    await summary.click();
    assert.equal(await menu.evaluate((m) => m.open), true);
    const list = await menu.locator("ul").boundingBox();
    assert.ok(list.y + list.height <= (await summary.boundingBox()).y, "the list opens upwards");
    assert.ok(await menu.locator("li a img").count() > 1, "each language has its flag");
    // The arrow turns to point up once the menu is open.
    await menu.evaluate((m) => Promise.all(m.getAnimations({ subtree: true }).map((a) => a.finished)));
    const arrow = await menu.locator(".fa-chevron-down").evaluate((i) => getComputedStyle(i).rotate);
    assert.equal(arrow, "180deg", "the arrow points up while the menu is open");
    await shot(page, "menu.png");
    await page.keyboard.press("Escape");
    assert.equal(await menu.evaluate((m) => m.open), false, "Escape closes the menu");
    assert.equal(await summary.evaluate((s) => s === document.activeElement), true, "focus returns to the button");
    await summary.click();
    await page.mouse.click(5, 5);
    assert.equal(await menu.evaluate((m) => m.open), false, "a press outside closes the menu");
}

(async () => {
    const browser = await chromium.launch();
    try {
        const desktop = await open(browser, { width: 1280, height: 900 });
        await checkFooter(desktop);
        await checkMenu(desktop);
        await checkForm(desktop);
        const phone = await open(browser, { width: 390, height: 844 });
        await phone.locator("form button.btn-main").click();
        await phone.locator(".field-error").waitFor();
        await shot(phone, "phone.png");
        for (const page of [desktop, phone]) {
            assert.deepEqual(page.navigations, [], "the page never navigates");
        }
        console.log("frame: all checks passed");
    } finally {
        await browser.close();
    }
})().catch((error) => {
    console.error(error);
    process.exit(1);
});
