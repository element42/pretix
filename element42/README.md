# Element42's fork of pretix

pretix as released, with the shop's pages redesigned: one Tailwind CSS frame
without Bootstrap or jQuery, a basket that holds what the buyer chose, and the
payment step that places the order. Nachtschaft's ticket shop runs it, with
Nachtschaft's plugin for its texts and look. The design is in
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

- `main`: the pretix release the fork is based on (v2026.9.5-1), with the
  shop's redesign. Each update is pushed to the public mirror
  https://github.com/element42/pretix (the job "mirror to GitHub" in
  `.onedev-buildspec.yml`), a fork of pretix's GitHub repository.
- `develop`: ticket resale (`docs/plans/pretix-resale.md`), which takes the
  redesign from `main`.

A new pretix release comes in by merging its tag, never by rebasing.

The fork adds a migration to pretix's own app,
`0312_voucher_allow_before_presale_start`, which the preregistration plugin's
first migration depends on. A pretix release with its own `0312_…` (or later
migrations from `0311`) then leaves `pretixbase` with two leaves, and
`migrate` refuses. Neither migration is renamed or renumbered: a database
that applied one keeps its record by name, and moving the fork's
dependency would make Django refuse those databases as inconsistent. After
the merge, a merge migration in `src/pretix/base/migrations/` joins the two
leaves: `cd src && python manage.py makemigrations --merge pretixbase` in a
development checkout writes it (not the Nix-built `pretix-manage`, whose
files are read-only), or by hand, a migration whose `dependencies` name both
leaves and whose `operations` is empty. The plugin's migrations keep their
dependency, which still lies on the merged graph. This recurs: upstream's
next migration follows upstream's own leaf, not the merge, so each pretix
release that adds a `pretixbase` migration needs a merge migration of its
own.

## What the fork changes in pretix's own code

A merge looks here first: these are the only places where a pretix release
can conflict with the fork. Paths below `src/pretix/presale/templates/` are
written from `pretixpresale/`.

### Tools and build

| File | Change | Why |
| --- | --- | --- |
| `element42/` | the preview, the test runner, the browser checks, the package build (`flake.nix`: `packages.pretix`, `lib.withFork`, which compile `shop.css` with Tailwind) and this file | tools for the fork, not part of pretix |
| `src/pretix/presale/styles/shop.css` | the Tailwind source, built into `static/pretixpresale/shop/shop.build.css` | the new frame's stylesheet; outside `static/`, where collectstatic would fail on its `@import` |
| `src/pretix/static/pretixpresale/shop/.gitignore` | ignores `shop.build.css` | the built stylesheet is not checked in |
| `src/pretix/settings.py` | the `shop` field renderer beside pretix's | forms on the new frame render with `layout="shop"` |
| `README.rst` | a section "This fork" under the title: an overview of what the fork adds and changes, for buyers, organisers and plugins | the GitHub mirror's front page says what this repository is |
| `.onedev-buildspec.yml` (new) | the job "mirror to GitHub": each update of `main` is pushed, without force, to https://github.com/element42/pretix with the job secret `github-mirror-token` | the shop's footer links the source there |

### Frames and templates

| File | Change | Why |
| --- | --- | --- |
| `pretixpresale/legacy/` | pretix's frames (`base.html`, `event_base.html`, `organizer_base.html`) and its checkout frame (`checkout_base.html`), moved here unchanged except for `data-frame="legacy"` and the paths they extend; pretix's event page (`event_index.html`) and its waiting page (`waiting.html`), moved here unchanged | pages not yet redesigned keep Bootstrap; event series and seating plans keep pretix's event page; the admin keeps pretix's waiting page |
| `pretixpresale/{base,event/base,organizers/base}.html` | new frames in the shop's look, without Bootstrap or jQuery, with pretix's block names; the test-mode notice's link to the time machine has Font Awesome 7's clock | the redesign's frame (`data-frame="shop"`) |
| `pretixpresale/shop/` | the new frame's partials: messages, the footer (two centred rows: the organiser's and plugins' links, the customer login and the language button; under them pretix's credit, which reads "powered by pretix" in every language, still links pretix.eu as pretix's licence asks and keeps a white-label name an admin entered, and a button with the GitHub mark that links this fork's source, github.com/element42/pretix), the language menu (a button with the flag of the language in use; each language with its flag and its own name); the event page's head, status, presale notice, product card and voucher pop-up; the basket, its time and the way back to the shop; the confirm texts and the forms per ticket; the order pages' head, status, event, details, cancellation terms, refunds and approval notice | the redesigned pages are built from them |
| `event/index.html` | the event page in the shop's look: the event's head, a card per product with a stepper, one form that sets the basket and goes on to the checkout, the voucher's pop-up, the basket in the header and its pop-up; when nothing can be bought, one button under the products for the waiting list, straight to a product's sign-up when there is one to wait for | the redesign's event page |
| `event/cart.html` (new) | the basket's own page | where the header's basket leads without scripts |
| `event/checkout_base.html`, `checkout_questions.html`, `checkout_payment.html`, `checkout_confirm.html`, `checkout_payment_form_default.html` | the checkout in the shop's look, as two steps: the buyer's details, then pay, which places the order; the confirm page in the same look for a flow that still reaches it | the redesign's checkout |
| `event/order_base.html` (new), `order.html`, `order_cancel.html`, `order_modify.html`, `order_pay.html`, `order_pay_change.html`, `order_pay_confirm.html`, `position.html`, `position_modify.html`, `fragment_downloads.html`, `fragment_order_status.html`, `payment_qr_codes.html` | the order and ticket pages in the shop's look, on one frame for orders (`order_base.html`); payment QR codes drawn on the server | the redesign's order pages |
| `event/voucher.html`, `voucher_form.html`, `waitinglist.html`, `waitinglist_remove.html`, `resend_link.html`, `cookies.html`, `offline.html`, `waiting.html`, `organizers/index.html`, `organizers/accessibility.html` | in the shop's look | the redesign's other pages |
| `event/checkout_addons.html`, `checkout_customer.html`, `checkout_membership.html`, `order_change.html`, `order_change_confirm.html`, `order_giftcard.html`, `position_change.html`, `position_change_confirm.html`, `position_giftcard.html`, `timemachine.html`; `organizers/calendar*.html`, `organizers/customer_*.html`; `pretixplugins/paypal2/pay.html`, `pretixplugins/stripe/sca.html`, `sca_return.html` | extend `legacy/…` | a page changes frame only when it is redesigned |
| `fragment_cookie_consent.html` (new), `fragment_modals.html` | the cookie dialog, split out of `fragment_modals.html` | both frames include it |
| `event/index.html` | "Resend order link" is no longer among the buttons under the products | owner, 2026-12-20: the resend page is then reached through the order emails or a footer link, which `pretix_nachtschaft` supplies as "Ticket kwijt?" |
| `src/pretix/presale/styles/shop.css` | the buttons under the products (`.chips`) are a grid of equal-width buttons, two to a row, an odd last one across the row; each button's icon and label left, its "›" right | owner, 2026-12-20: "Voucher" and the plugins' buttons line up; a lone "Voucher" spans the row |
| `pretixplugins/banktransfer/checkout_payment_form.html`, `fragment_bank_details.html` (new), `pending.html` | the bank account shows only once the order is placed, in a small table with a copy button per line | the buyer transfers to an order, not to a basket |

### Static files

| File | Change | Why |
| --- | --- | --- |
| `src/pretix/static/pretixpresale/shop/vendor/` | Font Awesome Free 7.1.0 (solid icons; from XYZA's copy, with the owner's permission) and 34 flags of flag-icons 7.6.0 (MIT), each with its licence | the new frame's icons and the language menu's flags, served as files |
| `src/pretix/static/pretixpresale/shop/js/` | `task.js` (how every form is sent: once, following its task, with a busy button; the other scripts use it), `waiting.js` (the waiting page goes on once the task is done), `forms.js` (a form's messages under the field instead of the browser's bubble), `menus.js` (Escape, a press outside and one open menu at a time), `stepper.js` (– and + around a quantity; on a voucher's page the rows share its uses), `choose.js` (greys the main button while nothing is chosen), `dialog.js` (opens a `<dialog>` from a link), `asynctask.js` (sends a pretix task form in the background, through `task.js`), `basket.js` (changes the basket in place), `countdown.js` (the basket's time left), `copy.js` (copy buttons), `payment.js` (the pay button names the chosen method's amount) and `questions.js` (shows a question only while it applies, as pretix's scripts do on the legacy frame) | the new frame's scripts, loaded as modules |

### Python

| File | Change | Why |
| --- | --- | --- |
| `src/pretix/base/channels.py`, `base/models/orders.py` | `SalesChannelType.accept_late_payments` (`None` keeps the event's setting; `False` refuses, `True` accepts); `Order._can_be_paid` lets it replace `payment_term_accept_late` | a resale order that expired may have lost its ticket to someone else, so it must not be paid late |
| `src/pretix/base/models/orders.py`, `base/services/orders.py`, `base/services/cart.py`, `presale/views/checkout.py`, `presale/checkoutflow.py`, `presale/utils.py` | the cart's `CheckoutSession` row is the cart's lock (`lock_cart`), taken first by whoever changes or orders the cart, and after the order the record of what it became (`record_order`; pretix deletes the row). `perform_order` gives a cart ordered again its order. The pay and confirm forms carry a number of their own (`placement`), which the visitor's session keeps with the cart: sent again, the form leads to the order it placed (`placed_order`, `order_url`), never another form or another visitor. `set_quantities` starts over when another task changed the cart meanwhile (`CartChanged`) | a second press on "Pay" led to "Your cart is empty", and two tasks that set the same count both added it |
| `src/pretix/base/context.py` | `get_powered_by_parts`: the white-label name and link and the source code's address, for a frame that lays the credit out itself | the new footer keeps pretix's licence notices |
| `src/pretix/base/forms/questions.py` | `NamePartsWidget` can give each part its own label, in a fieldset whose legend, for screen readers only, is the question's label | the shop's name fields |
| `src/pretix/base/services/cart.py` | `CartManager.set_quantities` and the task `set_cart_quantities`; an amount that is the order by itself (`amount_only`) is refused under the lowest price instead of raised to it; the free price's parsing moves into `CartManager._custom_price`, which adding uses as before; a voucher whose every use the buyer's own cart holds is refused with its own message (`voucher_in_own_cart`), not pretix's "locked in other carts" | the basket sets each product's quantity in one step, and says whose cart holds a voucher's uses |
| `src/pretix/base/settings.py` | `shop_background_image` and `shop_background_style` (event and organiser); `show_included_tax` (default off) | the shop's background; the taxes a gross price includes show only where the organiser asks for them |
| `src/pretix/base/templatetags/html_time.py` | `html_event_date`: an event within one day (or ending the night after) as its day written out, in the language's `EVENT_DAY_FORMAT` | the event page's date, with the times on the line under it |
| `src/pretix/base/templatetags/locale.py` | a `language_flag` filter: the path of a language's flag-icons SVG, or nothing | the footer's language menu |
| `src/pretix/base/templatetags/urlreplace.py` | a `return_path` tag: the page's path and query without the parameters a cart action adds (`require_cookie`, `voucher_invalid`, `cart_id`, `take_cart_id`), escaped as `get_full_path` escapes it | the basket's and the voucher page's forms come back to the page they are on, without collecting those parameters |
| `src/pretix/base/templatetags/qr_svg.py` (new) | `qr_svg`: a QR code as inline SVG | payment QR codes without scripts |
| `src/pretix/base/templatetags/versioned_static.py` (new) | `versioned_static`: a static file's address with a version from its contents | the shop's files keep their names between releases |
| `src/pretix/base/views/tasks.py` | `waiting_template`: the shop's waiting page for the shop, pretix's for the rest | the page while a form sent the ordinary way is processed |
| `src/pretix/helpers/formats/{en,de}/formats.py`, `nl/` (new) | `EVENT_DAY_FORMAT` per language ("Sunday, 27th December 2026", "Sonntag, 27. Dezember 2026", "zondag 27 december 2026") | the event page's date |
| `src/pretix/control/forms/event.py`, `organizer.py`, `control/templates/pretixcontrol/event/settings.html`, `event/tax.html`, `organizers/edit.html` | the background's fields on the design settings; `show_included_tax` on the tax settings | the admin sets them |
| `src/pretix/control/views/event.py` | copying the organiser's design settings skips one the organiser has not set | an event without its own image follows the organiser's |
| `src/pretix/presale/checkoutflow.py` | `OrderPlacementMixin`, taken out of `ConfirmStep`; `PaymentStep` uses it to place the order when its post carries `place_order=1`, the confirm texts' checkboxes and the total the buyer saw (`shown_total`, before a method's fee); its context gains `confirm_messages`, `confirm_page_content` and `shown_total`; it still applies to a request for its task's result (`?async_id`), when the placed order has emptied the basket | the pay page chooses the method and places the order in one step; without `place_order` pretix's two steps work as before |
| `src/pretix/presale/context.py`, `shop_theme.py` (new), `views/theme.py` | `shop_theme`: an event's or organiser's design settings as the CSS variables `shop.css` reads, served as a stylesheet with a version in its address | the shop's colours, font, radius and background |
| `src/pretix/presale/forms/checkout.py` | `ContactForm` names the checkboxes plugins add (`checkbox_names`, `checkboxes`) and the fields they mark `optional` (`optional_names`, `optional_fields`); `checkout_questions.html` shows the checkboxes in a panel of their own, below the details, and the optional fields after the buyer's name, with "(optional)" behind the label (`ShopFieldRenderer`) | an opt-in stands apart from the buyer's details, as the confirm texts do on the pay page |
| `src/pretix/presale/forms/renderers.py` | `ShopFieldRenderer`: fields one under the other, errors and help as text the field names, pretix's classes and required marks | forms on the new frame |
| `src/pretix/presale/forms/waitinglist.py` | a single product to wait for is a hidden field | no choice to make |
| `src/pretix/presale/signals.py`, `doc/development/api/general.rst` | three signals: `item_price_note` (a line under a price), `item_listing_overrides` (a product's availability words and whether its price shows) and `waitinglist_info` (the waiting list's explanation) | a plugin can say what a fee is, list products before their sale and explain its own waiting list |
| `src/pretix/presale/signals.py`, `presale/templates/pretixpresale/event/index.html`, `doc/development/api/general.rst` | a new signal, `front_page_buttons` (`request`, `subevent`), sent as `front_page_bottom` is but never in the widget: receivers return `btn-chip` links, shown after "Voucher" among the buttons under the products, which show when vouchers do or a receiver answers | owner, 2026-12-20: a plugin adds a button there (the resale plugin's "Resale") |
| `src/pretix/base/models/orders.py`, `presale/templates/pretixpresale/event/fragment_downloads.html` | `OrderPosition.blocked_display_reasons`: the text of every block that pretix or a plugin explains through `orderposition_blocked_display` (pretix's own receiver in `control/logdisplay.py` gives "Blocked manually" for `admin` and "Blocked because of an API integration" for `api:*`); the order pages show these to the holder, and "This ticket is blocked." only for a block nobody explains | a plugin that blocks a ticket can tell its holder why |
| `src/pretix/presale/signals.py`, `presale/views/order.py`, `presale/templates/pretixpresale/event/fragment_downloads.html`, `presale/templates/pretixpresale/event/order.html`, `presale/styles/shop.css`, `doc/development/api/general.rst` | a new signal, `order_position_actions` (`order`, `position`, `request`), sent with `send_robust` per ticket row of the order page (not the position page): a plugin's answer, HTML or a dictionary, gives buttons that stand before the ticket's download buttons (also when it has none), a `status` line under the ticket's name, a `tone` (`warning` or `danger`, else ignored; the strongest wins) that tints the ticket's row orange or red (`row-warning`, `row-danger` in `shop.css`), and `order_actions` shown once in the order's row of buttons at the bottom of the page (`order.html`, after "Change details"); a receiver that raises is logged and left out. The order page lists every ticket in a row of its own (`TicketPageMixin.ungrouped_rows`), also where pretix would show identical tickets as one row with a count | a plugin can put a ticket's own action and state (the resale plugin's "Resell", "Withdraw" and "Offered for resale") with the ticket, and a button for the whole order (its "Resale") among the order's buttons |
| `src/pretix/presale/productlist.py` | `annotate_listing` gives each listed item and variation `price_notes` and `listing` from the signals | the event page and the voucher page show the same notes and states |
| `src/pretix/presale/shop_products.py` (new) | `product_rows` and `cart_quantities`: a row per product and variation with its price, state, quota left and the basket's count (a free price sold once per order is an amount alone, `amount_only`); `shop_rows_context` moves the waiting list to the page's button when nothing can be bought | the event page's cards and steppers; one waiting-list button, as in the mockups |
| `src/pretix/presale/shop_basket.py` (new) | `shop_basket` and `order_basket`: the basket as lines the buyer changes as one, and an order's as the same lines without buttons | the basket in the header, pop-up, page and pay step; the order pages |
| `src/pretix/presale/style.py` | `get_fonts` leaves a font without a TrueType file for each style out of the fonts for PDFs, and the font signals say so | the shop's plugin registers its font as WOFF2 for the web pages; with it among the PDF fonts every ticket PDF failed |
| `src/pretix/presale/urls.py` | `cart/` (`event.cart.page`); `cart/set` beside each `cart/add`, named `event.cart.set`; `shop-theme.css` for events and organisers | |
| `src/pretix/presale/views/__init__.py`, `views/checkout.py`, `views/event.py` | `release_expired_cart`: the event page and each checkout step, on a page load, empty a basket whose time has run out and say so | when the timer ends the tickets go back; a form sent from an older page keeps pretix's re-check |
| `src/pretix/presale/views/cart.py` | `CartPage` (the basket's page), `CartSet`, `CartAdd` with its posted items read through `_items_from_post`, and `_quantities_from_post_data`, which also reads the rows that are an amount alone (`_amount_only`); `RedeemView` annotates its items as the event page does, counts the voucher's room for its steppers once (`voucher_room`) and refuses a page with none left, saying whether the buyer's own cart holds the uses (`voucher_in_own_cart`) or another cart does; before the sale start and after the sale end, an unknown code says it is not known instead of pretix's "has not yet started" or "has ended"; other refusals give way to those as before; with no use left for its steppers, the page shows the reason without rows or button | the basket's steppers post the quantity they show |
| `src/pretix/presale/views/event.py` | `EventIndex` serves the legacy page for event series and seating plans, and adds the product rows and the basket | the event page |
| `src/pretix/presale/views/order.py` | the order's basket in the context; retrying a payment and changing its method go on to `pay/complete` (`complete_payment_url`) instead of the confirm page | the order pages; a chosen method goes straight to its provider |
| `src/pretix/presale/views/waiting.py` | the context gains `waitinglist_info`, for the item and variation in the query; the confirmation no longer says the product is available "again" | the list also takes sign-ups before the sale |
| `src/pretix/base/channels.py`, `presale/middleware.py`, `presale/utils.py`, `presale/views/cart.py` | `SalesChannelType.presale_cart` (default off); the middleware sets `request.resolver_match` before choosing the channel, so a widget's cart namespace reads its own cart; `start_cart_in_sales_channel` gives the visitor a new cart in such a channel, emptying their previous cart for the event; the cart and checkout pages (`CART_URL_NAMES`) run in the cart's channel (`get_presale_sales_channel`, `cart_sales_channel_identifier`), every other shop page in `web`; adding, setting or creating from `web` on such a cart first starts a fresh `web` cart | a plugin's own sales channel (resale) can sell through the shop's cart and checkout; no cart or order mixes channels |
| `src/pretix/_base_settings.py` | `pretix.plugins.resale` in `INSTALLED_APPS`, after `pretix.plugins.preregistration` | the resale plugin (`src/pretix/plugins/resale/`) is part of the fork; an event turns it on as any plugin |
| `MANIFEST.in` | `recursive-include src/pretix/plugins/resale/templates *` and `recursive-include src/pretix/plugins/resale/static *` | the resale plugin's templates (the settings page, the resale page, the order page's resale panels) and its stylesheet go into the package, as each built-in plugin's do |
| `src/pretix/presale/shop_basket.py`, `presale/templates/pretixpresale/shop/basket.html` | the basket of a cart started in a channel with `presale_cart` has no count steppers on any page, the event page's header among them (`Basket.steppers`, from the cart's session): a bin per position posts to `event.cart.remove` | the steppers post to `event.cart.set`, which stays in `web` and would start a fresh `web` cart |
| `src/pretix/base/models/vouchers.py`, `base/migrations/0312_voucher_allow_before_presale_start.py` (new), `base/services/cart.py`, `base/services/orders.py`, `control/forms/vouchers.py`, `api/serializers/voucher.py`, `control/templates/pretixcontrol/vouchers/{detail,bulk,bulk_edit}.html`, `presale/views/{cart,checkout,event}.py`, `presale/templates/pretixpresale/event/voucher.html`, `shop/product.html` | a voucher field `allow_before_presale_start` ("Allow buying before the sale start", default off), in the admin's forms and the API; before the presale period starts, a basket and an order whose every line carries such a voucher (valid, not used up) may be filled and placed; the voucher page shows its products for sale (`sale_open`); the end of the presale period and each product's own sale times still apply | preregistration's invitations let a registered buyer in before the sale opens, without a hidden product |
| `src/pretix/locale/{nl,nl_Informal,de,de_Informal}/LC_MESSAGES/django.po` | the redesign's texts, the scripts' words among them (they reach the scripts through data attributes), pretix's own texts the redesigned pages use that the Dutch catalogue lacked, and every text of the preregistration and resale plugins (their pages, settings pages, warnings, emails' durations, webhook messages, log entries and shredder) | every redesigned page, and the preregistration and resale plugins, in Dutch and German, formal and informal |

### Tests

| File | Change | Why |
| --- | --- | --- |
| `src/tests/presale/test_redesign_*.py` (new) | the frames, the basket, setting its quantities, the checkout and placing the order, the event page, the order and other pages, the field renderer, the expired reservation, the theme, the signals and the translations | the redesign's tests |
| `src/tests/{base,presale,api}/test_voucher_before_presale.py` (new), `src/tests/api/test_vouchers.py` | a voucher that allows buying before the sale start: the model, the forms, the API, the basket, the voucher page and the order; the API's voucher result carries the new field | |
| `src/tests/presale/test_cart_sales_channel.py` (new) | a cart started in a channel with `presale_cart`: the cart and checkout pages and the order run in it, the event page stays in `web`, a channel without it is refused, the previous cart is emptied, the tests' environ override still wins, a widget's cart namespace keeps its own channel, a type whose `presale_cart` is not `True` is refused, a logged-out login-tied cart runs in `web`, the basket has no steppers, and a `web` change starts a fresh `web` cart | the shop cart in another sales channel |
| `src/tests/presale/test_blocked_reason.py` (new) | a blocked ticket shows the reason a plugin names through `orderposition_blocked_display`; a block nobody explains keeps "This ticket is blocked." | |
| `src/tests/presale/test_order_position_actions.py` (new) | `order_position_actions`: buttons beside a ticket's downloads, also without them, not on the position page; a row and an action per identical ticket; a receiver that raises is left out; the status line, the order's buttons and the row tones | |
| `src/tests/base/test_channel_late_payments.py` (new) | a sales channel that refuses late payments: an expired order cannot be paid, a pending one can, and web orders keep the event setting | |
| `src/tests/presale/test_web_only_fonts.py` (new) | a font with only a WOFF2 file stays on the web, is left out of the PDF fonts, and the PDF renderer registers its fonts beside it | the shop's plugin registers such a font |
| `src/tests/presale/test_event.py` | `ItemDisplayTest` reads the new event page's classes (`.ticket-name`, `.ticket-price`, `article.ticket`, `.tickets-title`) and compares "SOLD OUT" without case; `test_bundle_mixed_tax_rate` turns `show_included_tax` on | the same assertions on the new markup, with the tax note pretix shows by default |
| `src/tests/presale/test_cart.py`, `test_widget.py` | read the basket's new classes (`.basket .basket-line`); `test_voucher_doubled` expects the own-cart message (`voucher_in_own_cart`) | the same assertions on the new markup and message |
| `src/tests/concurrency_tests/test_preregistration_locking.py` (new) | two preregistration passes on PostgreSQL: the second waits for the first's lock and skips its sign-up, and two sign-ups cannot both hold tickets past the cap | the plugin's lock, proven on the database that has it; the tests skip on SQLite |
| `src/tests/concurrency_tests/test_order_creation_locking.py` | `test_membership_race_condition_prevented_by_locks` expects the refused basket gone | its basket has expired, and the page the refusal leads to releases it |
| `src/tests/presale/test_checkout.py` | baskets that the tests expect to be taken still have time left; the details page shows the time left in place of the basket | an expired basket is released on the next page load |
| `src/tests/presale/test_orders.py` | the payment method's changes (`test_change_paymentmethod_with_rounding_change`, `_giftcard`, `_giftcard_partial`) go on to `pay/complete`, not the confirm page | a chosen method goes straight to its provider |
| `src/tests/plugins/test_returnurl.py` | `test_redirect_once` follows the changed payment method to `pay/complete`, not the confirm page | a chosen method goes straight to its provider |
| `src/tests/helpers/test_payment.py` | the apostrophe test looks for the QR code drawn from the unescaped data, not for pretix's JSON | the shop draws the codes on the server |
| `src/tests/testdummy/` | the test provider can redirect before the order (`testdummy_redirect_prepare`); a checkout step after payment (`testdummy_extra_step`) and a confirm page notice (`testdummy_confirm_content`), each only with its setting; a receiver for each shop signal (`testdummy_price_note`, `testdummy_listing`, `testdummy_listing_text` for an answer that is no dictionary, `testdummy_waitinglist_info`); receivers for the front page's top and bottom (`testdummy_front_page`); an `orderposition_blocked_display` receiver that names the block `testdummy:resold`; `order_position_actions` receivers for buttons, a status with an order action, one that raises, and two tones (`testdummy_position_actions`, `testdummy_position_status`, `testdummy_position_actions_raise`, `testdummy_position_tone`, `testdummy_position_second_tone`) | for the payment step's and the shop signals' tests |

Everything else is pretix's own code, unchanged.

The shop's stylesheet is built, not checked in: a pretix built from this
source without the flake runs, before `collectstatic`,
`tailwindcss --input src/pretix/presale/styles/shop.css --output src/pretix/static/pretixpresale/shop/shop.build.css --minify`
(Tailwind 4). Without it every redesigned page fails to find the stylesheet.

## The shop's frames

While the redesign runs, the shop has two frames:

- **The new frame** (`data-frame="shop"`): `pretixpresale/base.html`, with
  `event/base.html` and `organizers/base.html` on it. Tailwind
  (`shop.css`), the shop's scripts as modules, no Bootstrap or jQuery, no
  inline script or style, and pretix's block names, so a page keeps its
  blocks when it moves. Its pages are built from the partials in `shop/`.
- **The legacy frame** (`data-frame="legacy"`): pretix's own frames, kept in
  `legacy/` as they were. Pages not yet redesigned extend it: the add-ons,
  customer and membership steps, changing an order or a ticket, gift cards,
  the time machine, the calendars, customer accounts, the payment
  providers' own pages, and pretix's event page for event series and
  seating plans.

`src/tests/presale/test_redesign_frames.py` lists every shop template in
exactly one of `REDESIGNED` and `LEGACY`, and fails when a template is in
neither or extends the other list's frame.

A page moves to the new frame in one change:

1. Its template extends `pretixpresale/event/base.html` (or
   `organizers/base.html`) instead of `legacy/…`, and is rewritten from the
   `shop/` partials and `shop.css`'s classes. Forms render with
   `layout="shop"`. pretix's field names, ids and class hooks stay, so
   pretix's tests and plugins still find them.
2. The page works without JavaScript: its scripts only improve it.
3. Its name moves from `LEGACY` to `REDESIGNED`.
   `test_redesign_translations.py` then reads its texts and fails on any
   missing from the Dutch and German catalogues, formal and informal.
4. `element42/browser/check.cjs` gains the page, so the browser check
   screenshots it, runs axe and opens it without JavaScript.

## The preregistration plugin

`src/pretix/plugins/preregistration/` is a plugin of its own (not a change
to pretix's code), with its tests in `src/tests/plugins/preregistration/`.
Visitors sign up on the event page before the sale; at the link time each
sign-up gets an email with a personal voucher link that opens the sale
before the public sale start. The design is `docs/plans/preregistration.md`
in mono/apps (on its design branch).

- **Settings** (the event's settings, "Preregistration", for whoever may
  change the event's general settings): on or off, the link time (fixed once
  links have gone out), the quota whose products the links buy, tickets per
  link, hours a link is valid, how many tickets the oldest sign-ups' links
  hold until the sale start (0: none), and the email's subject and three
  texts: a plain link, a link that holds tickets, and a link sent after the
  sale start. The subject takes `{event}`; the texts take `{event}`, `{url}`
  (required), `{code}`, `{tickets}` ("4 tickets") and `{duration}`
  ("5 hours"), in the language of the text the email uses, and `{uses}`
  and `{hours}`, the numbers alone. The page warns, without refusing, about
  what to check before the link time (`checks.py`).
- **The pass** (`pretix-manage preregistration_pass`, for the deployment to
  run every minute on a timer of its own; the fork has none): sends the
  links that are due, releases the holds at the sale start and logs the
  opening. It fails, so the timer's unit fails and the host alerts, when a
  pass or a send failed or sign-ups are still without a link 10 minutes
  after sending began.
- **Sign-ups** (the event's menu, for whoever may view orders): the list
  and its CSV export; deleting one and sending its link again need the
  right to change orders.
- **Webhooks** for the links sent and the sale opened, with a ready
  `message` in the event's language; pretix's data shredder removes the
  sign-ups; copying an event keeps the settings but not the sign-ups, and
  the copy starts with preregistration off and no link time.

## The resale plugin

`src/pretix/plugins/resale/` is a plugin of its own, with its tests in
`src/tests/plugins/resale/`. A ticket holder who cannot come offers the
ticket for resale; another visitor buys it at a fixed price on the event's
resale page; the seller is refunded the price less a resale charge. The
design is `docs/plans/pretix-resale.md` in mono/apps. Its hooks in pretix's
own code are the rows above that name resale: the sales channel that refuses
late payments, the shop cart in another sales channel, the order page's
`order_position_actions` and block reasons, and the event page's
`front_page_buttons`.

- **Settings** (the event's settings, "Resale", for whoever may change the
  event's general settings): on or off, the window (by default from the sale
  start to the event's end), the resale charge (default 2.00) and its tax
  rule, the days until the seller's refund (default 7), and per resale
  product the ticket types it resells. A resale product is sold only in the
  resale sales channel, with a quota of its own. The plugin keeps that
  quota's size at the number of tickets for sale, whatever is filled in: on
  every offer and sale, when the settings, the quota or the event's test mode
  change, and in the periodic task. A quota shared with another product
  afterwards, or a product taken back into the shop, is left alone: the page
  then sells none, and the settings page says so. Resale cannot be turned on
  without a payment method in the resale channel and the event sold there.
  A product with open offers, or in an unpaid resale order or a live cart,
  cannot be taken out of the settings. The page warns, without refusing,
  about a payment term not in minutes, without automatic expiry or with an
  expiration delay, a shop sale that ends before the resale window, a
  check-in list that has a ticket type but not its resale product, and order
  emails without `{resale_note}`.
- **Offering** (the order page): each ticket that can be resold has
  "Resell", to a page that says what the seller gets back and when. An
  offered ticket stays valid; "Withdraw" takes it back, unless someone is
  buying it, and whatever makes it unsellable withdraws it too: a check-in, a
  cancellation, a block, a new price or product, or an order that is no
  longer paid; the seller gets an email when they keep a valid ticket. A
  ticket is offered only while the resale page is open and only by an order
  of the event's own mode, test or real; an open offer of the other mode is
  not for sale until the mode is back. The order page's "Resale" button
  leads to the resale page.
- **Buying** (`resale/`, the event page's "Resale" button): each resale
  product with its price and service fee and a stepper; the tickets go into
  a cart in the resale channel, through the shop's own checkout. When the
  order is paid, it takes over the oldest offer: the seller's ticket is
  blocked ("Resold"), its price zeroed and the charge added as a fee. With
  no offer left the order is cancelled and refunded. Other products on the
  order are left alone. Vouchers are refused.
  Payment after the order expired is refused; one that still arrives is
  refunded, or left to the organiser when the order has other payments.
- **Refunds:** the periodic task refunds each seller the price less the
  charge once the days have passed, through pretix's automatic refunds. A
  refund that could not start is tried again; one that failed is reported
  and left to the organiser. So is one of an order with a refund made outside
  pretix (a chargeback, or a refund in the provider's dashboard) that the
  organiser has not dealt with, as the seller may have the money already. The
  periodic steps go on for an event whose
  plugin was unticked, until nothing is left to settle.
- **Alerts:** a visitor leaves an email address for the tickets they want
  and gets an email, at the same time as everyone else, when one is offered,
  at most once in 24 hours for one ticket and product; each email has a link
  that stops them. They are deleted once the resale window and the event have
  ended. An email that fails is tried again without holding up the others; the
  order logs one that keeps failing. A honeypot, a time stamp and a rate
  limit guard the form, and an address gets at most one confirmation a day.
  Plugins add fields to it (`alert_form_fields`)
  and receive each stored sign-up (`alert_stored`), as `README.rst`
  describes.
- **For the organiser:** log entries for each step; a notification and a
  webhook when the hand-over or a refund fails, and notifications for a
  failed step, a late payment left to the organiser and a seller's or a
  buyer's order cancelled after the sale. pretix's data shredder removes the alerts;
  copying an event keeps the settings with resale off, without the
  window and with no places for sale.
- **Emails:** to the seller when a ticket is offered, withdrawn, sold and
  refunded; to a visitor for an alert set and a ticket offered; to a buyer
  whose ticket was gone. They are fixed texts in the shop's languages, not
  settings.

## Tools

- `element42/preview.sh start|stop|restart|manage …`: the preview at
  `http://10.1.2.10:$PREVIEW_PORT/nachtschaft/` (default port 8095; the
  redesign uses 8097). It runs the plugin's demo (`nachtschaft_demo`: the
  events before, headstart and open), and pretix is built from this checkout.
  `PLUGIN_REF=<branch>` builds the plugin from that branch instead of the
  plugin's `main` that `flake.nix` locks. `restart` keeps the database: after a change to the
  demo, run `preview.sh manage nachtschaft_demo --preview`. Admin:
  `demo@nachtschaft.test` / `demo`.
- `element42/test.sh [pytest arguments]`: pretix's tests from this checkout
  against its built pretix, in an `e42 heavy` slot under eos's memory cap.
  By default it runs pretix's shop tests (`tests/presale`). `TEST_MEM`
  (default 3G) and `TEST_TIMEOUT` (default 30m) size the slot: the whole
  suite (`element42/test.sh tests`) takes `TEST_MEM=8G` and a few hours.
  The built package's static files are in the read-only Nix store, so the
  tests and the preview give django-compressor a writable root that links to
  them (`element42/static_root.py`), where it writes the widget's CSS.
- `element42/test-postgres.sh [pytest arguments]`: the tests that need
  PostgreSQL (`tests/concurrency_tests`, the preregistration plugin's tests)
  against a throwaway PostgreSQL 15, which it starts in a temporary directory
  and stops by that directory. It fails when a concurrency test is skipped,
  as they are without PostgreSQL. CI's `postgresql tests` job runs it; on
  eos, run it in a slot:
  `sg e42 -c "e42 heavy --mem 3G --timeout 30m -- element42/test-postgres.sh"`.
- `element42/verify.sh [pytest arguments]`: the whole check that CI's
  `verify` job runs on every pull request into main and on main: flake8 and
  isort over `src`, then pretix's whole suite on SQLite (`VERIFY_WORKERS`,
  default 4), without `tests/e2e`: as in pretix's own CI, those widget tests
  need Playwright's browsers. On eos it takes two slots:
  `sg e42 -c "e42 heavy --mem 8G --timeout 6h -- element42/verify.sh"`.
- `element42/browser-check.sh [URL] [screenshot directory]`: a check of the
  shop in Chromium against a running preview, under eos's memory cap. `CHECK`
  names it (default `frame`); `CHECK=check` goes through every page at phone
  and desktop width, with axe and without JavaScript. No check lets a page
  submit a form or navigate. `element42/browser/README.md` lists the
  checks and how to run `check`.
