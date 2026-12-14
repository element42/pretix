// The shop frame in a browser: the backdrop's layer, the form messages under
// a field, the muted button, the footer row and the language menu, on the
// event's resend page, and the event page's form sending again after Back.
// Run through element42/browser-check.sh against a running preview:
// node frame.cjs <event URL> [screenshot directory].
//
// The page never submits a form or navigates (PROCESS-6): every submit is
// cancelled and counted, any request but GET is refused, and a navigation
// after the first load fails the check.
//
// It checks the page as a buyer gets it: every stylesheet and script the
// page loads, the plugin's included.
const { chromium } = require("@playwright/test");
const assert = require("node:assert/strict");
const path = require("node:path");

const base = process.argv[2];
const shots = process.argv[3];
const url = new URL("resend/", base).href;

async function open(browser, viewport, address = url) {
    const page = await browser.newPage({ viewport, deviceScaleFactor: 2 });
    await page.addInitScript(() => {
        window.__submits = 0;
        window.addEventListener("submit", (event) => {
            event.preventDefault();
            window.__submits += 1;
        }, true);
    });
    await page.route("**/*", (route) => (route.request().method() === "GET" ? route.continue() : route.abort()));
    await page.goto(address, { waitUntil: "load" });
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
    // The button's colour once its transition has ended, hovered or not.
    const background = async (hovered = false) => {
        if (hovered) await button.hover();
        else await page.mouse.move(0, 0);
        await button.evaluate((b) => Promise.all(b.getAnimations().map((a) => a.finished)));
        return colour(button, "backgroundColor");
    };
    const isWhite = (c) => c.r > 240 && c.g > 240 && c.b > 240;

    // A required field's mark is for screen readers: the page shows none.
    const mark = page.locator(".form-group .control-label .label-required");
    assert.equal((await mark.innerText()).trim().length > 0, true, "the label names the field required");
    const markBox = await mark.boundingBox();
    assert.ok(markBox.width <= 1 && markBox.height <= 1, `the required mark is hidden from sight (${markBox.width}x${markBox.height})`);

    // Dark while the address is missing, under the pointer too.
    assert.ok((await background()).a <= 0.15, "the button is dark while the form misses something");
    assert.ok((await background(true)).a <= 0.2, "the button stays dark under the pointer");

    // Pressing it says what is missing, under the field, and sends nothing.
    await button.click();
    const error = page.locator(".form-group .field-error");
    await error.waitFor();
    assert.equal((await error.innerText()).trim(), words.messageRequired);
    assert.equal(await error.locator("i.fa-circle-exclamation").count(), 1);
    assert.equal(await email.getAttribute("aria-invalid"), "true");
    assert.ok((await email.getAttribute("aria-describedby")).split(" ").includes(await error.getAttribute("id")));
    // forms.js moves the focus one task after the "invalid" events, once every
    // field has its sentence: wait for it rather than read it at once.
    const focused = await page.waitForFunction((e) => e === document.activeElement, await email.elementHandle(), { timeout: 2000 })
        .then(() => true, () => false);
    assert.equal(focused, true, "the field takes focus");
    const border = await colour(email, "borderTopColor");
    assert.ok(border.r > border.g + 60 && border.a < 1, `the border is a dimmed red (${JSON.stringify(border)})`);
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
    const dimmed = await background();
    assert.ok(isWhite(dimmed) && dimmed.a >= 0.6 && dimmed.a <= 0.85, `the button is a dimmed white once the form is complete (${dimmed.a})`);
    await shot(page, "ready.png");
    const bright = await background(true);
    assert.ok(isWhite(bright) && bright.a === 1, "the button is bright white under the pointer");
    await shot(page, "hover.png");

    // Complete, the button sends (the check cancels it).
    await button.click();
    assert.equal(await page.evaluate(() => window.__submits), 1);
}

// What the shop renderer gives a field the server sent back with an error
// (tests/presale/test_redesign_renderer.py pins this markup), and a group of
// two fields. The page swaps them in, because the check never sends a form.
const SERVER_ERROR = `
<div class="form-group shop-field required has-error" id="server-group">
  <label class="control-label" for="id_email">E-mail<i class="label-required">required</i></label>
  <input type="email" name="email" id="id_email" class="form-control" required aria-invalid="true"
         aria-describedby="help-for-id_email-0 help-for-id_email-1">
  <p class="help-block field-error" id="help-for-id_email-0"><i class="fa-solid fa-circle-exclamation" aria-hidden="true"></i><span>We know no order for this address.</span></p>
  <p class="help-block" id="help-for-id_email-1">The address you ordered with.</p>
</div>
<div class="form-group shop-field required" id="pair-group">
  <label class="control-label">Name</label>
  <input type="text" name="given" class="form-control" required>
  <input type="text" name="family" class="form-control" required>
</div>`;

async function checkServerErrors(browser) {
    const page = await open(browser, { width: 1280, height: 900 });
    const words = await page.evaluate(() => ({ ...document.body.dataset }));
    await page.evaluate((markup) => {
        document.querySelector('form .form-group input[name="email"]').closest(".form-group").outerHTML = markup;
    }, SERVER_ERROR);
    const group = page.locator("#server-group");
    const email = group.locator("input");
    const hint = page.locator("#help-for-id_email-1");
    const isRed = (c) => c.r > c.g + 60;

    // The server's error is red with its icon; the hint beside it is not.
    assert.ok(isRed(await colour(page.locator("#help-for-id_email-0"), "color")), "the server's error is red");
    assert.ok(!isRed(await colour(hint, "color")), "a hint stays muted beside an error");
    assert.ok(isRed(await colour(email, "borderTopColor")), "the field the server refused has a red border");
    await shot(page, "server-error.png");

    // Sent again while still wrong, the field has one sentence, not two.
    await email.fill("buyer");
    await page.locator("form button.btn-main").click();
    assert.equal(await group.locator(".field-error").count(), 1, "one sentence under the field");
    assert.equal((await group.locator(".field-error").innerText()).trim(), words.messageEmail);
    assert.equal(await hint.count(), 1, "the hint stays");

    // Right, the field loses its error, its red and the group's.
    await email.pressSequentially("@example.org");
    assert.equal(await group.locator(".field-error").count(), 0);
    assert.equal(await email.getAttribute("aria-invalid"), null);
    assert.equal(await email.getAttribute("aria-describedby"), "help-for-id_email-1");
    assert.equal(await group.evaluate((g) => g.classList.contains("has-error")), false);
    assert.ok(!isRed(await colour(email, "borderTopColor")), "the border is no longer red");

    // In a group of two, one field put right leaves the other's error.
    const pair = page.locator("#pair-group");
    const [given, family] = [pair.locator('[name="given"]'), pair.locator('[name="family"]')];
    await page.locator("form button.btn-main").click();
    assert.equal(await pair.locator(".field-error").count(), 2);
    await given.fill("Ada");
    assert.equal(await pair.locator(".field-error").count(), 1);
    assert.equal(await pair.evaluate((g) => g.classList.contains("has-error")), true, "the group keeps its error while a field misses something");
    assert.ok(!isRed(await colour(given, "borderTopColor")), "the field put right is no longer red");
    assert.ok(isRed(await colour(family, "borderTopColor")), "the other field stays red");
    await family.fill("Lovelace");
    assert.equal(await pair.evaluate((g) => g.classList.contains("has-error")), false);
    assert.equal(await page.evaluate(() => window.__submits), 0);
    assert.deepEqual(page.navigations, [], "the page never navigates");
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
    const credit = page.locator('footer a[href*="pretix.eu"]');
    assert.equal((await credit.innerText()).trim(), "powered by pretix");
    await shot(page, "footer.png");
}

// The backdrop is the page's bottom layer without a negative z-index: Safari
// on the Mac drops a negative layer behind the panels' backdrop-filter and
// shows the bare page colour. The column stacks above it.
async function checkBackdrop(page) {
    const layers = await page.evaluate(() => {
        const z = (selector) => getComputedStyle(document.querySelector(selector)).zIndex;
        return { backdrop: z(".shop-backdrop"), column: z(".shop-column") };
    });
    assert.ok(Number(layers.backdrop) >= 0, `the backdrop has no negative z-index (${layers.backdrop})`);
    assert.ok(Number(layers.column) > Number(layers.backdrop), `the column stacks above the backdrop (${layers.column} over ${layers.backdrop})`);
}

async function checkMenu(page) {
    const menu = page.locator("details.language-menu");
    const summary = menu.locator("summary");
    // The button is the flag of the language in use and an arrow, no wider.
    const lang = await page.evaluate(() => document.documentElement.lang);
    const flag = await summary.locator("img").getAttribute("src");
    assert.equal(await summary.locator(".fa-globe").count(), 0);
    assert.ok(flag && /\/[a-z]{2}\.svg$/.test(flag), `the button shows a flag (${flag}, page in ${lang})`);
    const width = (await summary.boundingBox()).width;
    assert.ok(width < 90, `the language button is compact (${width}px)`);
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

// asynctask.js holds a form back while it is being sent. Back from the
// checkout restores the event page from the back-forward cache as it was left,
// mid-send; the form must send again. The check holds every post to cart.set
// unanswered, so nothing is sent on and the page never leaves, and fakes the
// restore with the pageshow event the browser fires.
async function checkSendAfterBack(browser) {
    const page = await open(browser, { width: 390, height: 844 }, base);
    const posts = [];
    await page.route("**/cart/set**", (route) => {
        posts.push(route.request().method());
    });
    const form = page.locator("form[data-asynctask]");
    const sent = async (count) => {
        for (let i = 0; i < 20 && posts.length < count; i += 1) await page.waitForTimeout(50);
        return posts.length;
    };
    await form.evaluate((f) => f.requestSubmit());
    assert.equal(await sent(1), 1, "the form posts in the background");
    await form.evaluate((f) => f.requestSubmit());
    assert.equal(await sent(2), 1, "a second press while sending posts nothing");
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })));
    await form.evaluate((f) => f.requestSubmit());
    assert.equal(await sent(2), 2, "after Back the form sends again");
    assert.deepEqual(page.navigations, [], "the event page never navigates");
    await page.close();
}

(async () => {
    const browser = await chromium.launch();
    try {
        await checkSendAfterBack(browser);
        const desktop = await open(browser, { width: 1280, height: 900 });
        await checkBackdrop(desktop);
        await checkFooter(desktop);
        await checkMenu(desktop);
        await checkForm(desktop);
        await checkServerErrors(browser);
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
