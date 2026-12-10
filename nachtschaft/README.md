# Nachtschaft's fork of pretix

pretix as released, with the shop's pages redesigned for Nachtschaft's shop:
one Tailwind CSS frame without Bootstrap or jQuery, a basket that holds what
the buyer chose, and the payment step that places the order. The design is in
mono/apps, `docs/plans/modern-redesign.md`, and the build plan beside it. The
licence is pretix's (GNU AGPL v3 with pretix's additional terms, `LICENSE`).

## Copyright and modifications

Element42 maintains this fork and has modified pretix since 2026-12-09.

- pretix's own files keep pretix's copyright notice. Those the fork changes
  are listed under "What the fork changes in pretix's own code" below, and
  `git log` dates each change.
- Files written for the fork are Copyright (C) 2026 Element42. They are
  published under pretix's licence: the GNU AGPL v3 with the additional terms
  in `LICENSE`.
- Files the fork adds under `src/pretix/static/` fall under `LICENSE`'s clause
  for that directory, the Apache License 2.0.
- pretix's `licenseheaders` job (`.github/workflows/style.yml`) would give the
  fork's files pretix's header. It does not run here; whoever runs it by hand
  excludes them.

## Branches

- `main`: the pretix release the fork is based on (v2026.9.3).
- `feat/modern-redesign`: the shop's redesign, merged into `main` when done.
- `develop`: ticket resale (`docs/plans/pretix-resale.md`), which takes the
  redesign from `main`.

A new pretix release comes in by merging its tag, never by rebasing.

## What the fork changes in pretix's own code

A merge looks here first: these are the only places where a pretix release
can conflict with the fork.

| File | Change | Why |
| --- | --- | --- |
| `nachtschaft/` | the preview, the test runner, the package build (`flake.nix`: `packages.pretix`, `lib.withFork`, which compile `shop.css` with Tailwind) and this file | tools for the fork, not part of pretix |
| `src/pretix/presale/templates/pretixpresale/legacy/` | pretix's three shop frames (`base.html`, `event/base.html`, `organizers/base.html`), moved here unchanged except for `data-frame="legacy"` and the paths they extend | pages not yet redesigned keep Bootstrap until their task moves them |
| `src/pretix/presale/templates/pretixpresale/legacy/event_index.html` | pretix's event page, moved here unchanged | event series and seating plans keep it until they are redesigned |
| `src/pretix/presale/templates/pretixpresale/event/index.html` | the event page in the shop's look: the event's head, a card per product with a stepper, one form that sets the basket and goes on to the checkout, the voucher's pop-up; pretix's basket box above it until the basket is redesigned | the redesign's event page |
| `src/pretix/presale/templates/pretixpresale/{base,event/base,organizers/base}.html` | new frames in the shop's look, without Bootstrap or jQuery, with pretix's block names | the redesign's frame (`data-frame="shop"`) |
| `src/pretix/presale/templates/pretixpresale/shop/` | the new frame's partials: messages, the footer (one centred row; pretix's credit reads "powered by pretix" in every language, still linking pretix.eu as pretix's licence asks) and the language menu (a button with the flag of the language in use; each language with its flag and its own name); the event page's head, product card, presale notice and voucher pop-up | |
| shop templates that extend a frame (presale, paypal2, stripe) | point at `legacy/…` until redesigned | a page changes frame only when its task redesigns it |
| `src/pretix/presale/templates/pretixpresale/fragment_cookie_consent.html` | the cookie dialog, split out of `fragment_modals.html` | both frames include it |
| `src/pretix/presale/styles/shop.css` | the Tailwind source, built into `static/pretixpresale/shop/shop.build.css` (not checked in) | the new frame's stylesheet; outside `static/`, where collectstatic would fail on its `@import` |
| `src/pretix/base/templatetags/locale.py` | a `language_flag` filter: the path of a language's flag-icons SVG, or nothing | the footer's language menu |
| `src/pretix/static/pretixpresale/shop/vendor/` | Font Awesome Free 7.1.0 (solid icons; from XYZA's copy, with the owner's permission) and 34 flags of flag-icons 7.6.0 (MIT), each with its licence | the new frame's icons and the language menu's flags, served as files |
| `src/pretix/static/pretixpresale/shop/js/` | `forms.js` (a form's messages under the field instead of the browser's bubble), `menus.js` (Escape, a press outside and one open menu at a time), `stepper.js` (– and + around a quantity), `choose.js` (greys the main button while nothing is chosen), `dialog.js` (opens a `<dialog>` from a link) and `asynctask.js` (sends a pretix task form in the background and follows its JSON) | the new frame's scripts, loaded as modules |
| `src/pretix/base/services/cart.py` | `CartManager.set_quantities` and the task `set_cart_quantities`; the free price's parsing moves into `CartManager._custom_price`, which adding uses as before | the basket sets each product's quantity in one step |
| `src/pretix/presale/views/cart.py` | `CartSet`, `CartAdd` with its posted items read through `_items_from_post`, and `_quantities_from_post_data`; `RedeemView` annotates its items as the event page does | the basket's steppers post the quantity they show |
| `src/pretix/presale/urls.py` | `cart/set` beside each `cart/add`, named `event.cart.set` | |
| `src/pretix/presale/checkoutflow.py` | `OrderPlacementMixin`, taken out of `ConfirmStep`; `PaymentStep` uses it to place the order when its post carries `place_order=1`, the confirm texts' checkboxes and the total the buyer saw (`shown_total`, before a method's fee); its context gains `confirm_messages`, `confirm_page_content` and `shown_total` | the pay page chooses the method and places the order in one step; without `place_order` pretix's two steps work as before |
| `src/pretix/presale/signals.py`, `doc/development/api/general.rst` | three signals: `item_price_note` (a line under a price), `item_listing_overrides` (a product's availability words and whether its price shows) and `waitinglist_info` (the waiting list's explanation) | a plugin can say what a fee is, list products before their sale and explain its own waiting list |
| `src/pretix/presale/productlist.py`, `src/pretix/presale/views/event.py` | `annotate_listing` gives each listed item and variation `price_notes` and `listing` from the signals; the event page calls it | the event page and the voucher page show the same notes and states |
| `src/pretix/presale/shop_products.py`, `src/pretix/presale/views/event.py` | `product_rows` and `cart_quantities`: a row per product and variation with its price, state, quota left and the basket's count; `EventIndex` serves the legacy page for event series and seating plans | the event page's cards and steppers |
| `src/pretix/presale/views/waiting.py` | the context gains `waitinglist_info`, for the item and variation in the query | |
| `src/tests/presale/test_redesign_frames.py` | tests for which frame each page uses, and for the new frame | |
| `src/tests/presale/test_redesign_cart_set.py` | tests for setting the basket's quantities | |
| `src/tests/presale/test_redesign_checkout.py` | tests for placing the order from the payment step | |
| `src/tests/presale/test_redesign_signals.py` | tests for the three shop signals | |
| `src/tests/presale/test_redesign_event_page.py` | tests for the event page | |
| `src/tests/presale/test_event.py` | `ItemDisplayTest` reads the new event page's classes (`.ticket-name`, `.ticket-price`, `article.ticket`, `.tickets-title`) and compares "SOLD OUT" without case | the same assertions on the new markup |
| `src/tests/testdummy/` | the test provider can redirect before the order (`testdummy_redirect_prepare`); a checkout step after payment (`testdummy_extra_step`) and a confirm page notice (`testdummy_confirm_content`), each only with its setting; a receiver for each shop signal (`testdummy_price_note`, `testdummy_listing`, `testdummy_listing_text` for an answer that is no dictionary, `testdummy_waitinglist_info`); receivers for the front page's top and bottom (`testdummy_front_page`) | for the payment step's and the shop signals' tests |

Everything else is pretix's own code, unchanged.

The shop's stylesheet is built, not checked in: a pretix built from this
source without the flake runs, before `collectstatic`,
`tailwindcss --input src/pretix/presale/styles/shop.css --output src/pretix/static/pretixpresale/shop/shop.build.css --minify`
(Tailwind 4). Without it every redesigned page fails to find the stylesheet.

## Tools

- `nachtschaft/preview.sh start|stop|restart|manage …`: the preview at
  `http://10.1.2.10:$PREVIEW_PORT/nachtschaft/` (default port 8095; the
  redesign uses 8097). It runs the plugin's demo (`nachtschaft_demo`: the
  events before, headstart and open), and pretix is built from this checkout.
  `PLUGIN_REF=<branch>` builds the plugin from that branch. Until the
  plugin's `feat/modern-redesign` carries `nachtschaft_demo`, start it with
  `PLUGIN_REF=chore/shop-preview`. Admin:
  `demo@nachtschaft.test` / `demo`.
- `nachtschaft/test.sh [pytest arguments]`: pretix's tests from this checkout
  against its built pretix, under eos's memory cap. By default it runs
  pretix's shop tests (`tests/presale`).
- `nachtschaft/browser-check.sh [event URL] [screenshot directory]`: the new
  frame in Chromium against a running preview (default
  `http://10.1.2.10:$PREVIEW_PORT/nachtschaft/open/`), under eos's memory
  cap: the form messages, the muted button, the footer row and the language
  menu (`browser/frame.cjs`), on the page as a buyer gets it, with every
  stylesheet it loads. The page never submits or navigates.
