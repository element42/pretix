# Nachtschaft's fork of pretix

pretix as released, plus ticket resale for Nachtschaft's shop. The design is
in mono/apps, `docs/plans/pretix-resale.md`. The licence is pretix's (GNU AGPL v3
with pretix's additional terms, `LICENSE`).

## Branches

- `main`: the pretix release the fork is based on (v2026.9.3).
- `develop`: the resale work.

A new pretix release comes in by merging its tag, never by rebasing.

## What the fork changes in pretix's own code

A merge looks here first: these are the only places where a pretix release
can conflict with the fork.

| File | Change | Why |
| --- | --- | --- |
| `src/pretix/_base_settings.py` | `pretix.plugins.resale` among the built-in plugins | resale ships with pretix |
| `MANIFEST.in` | resale's templates, static files and translations | packaged like the other built-in plugins |
| `src/pretix/base/channels.py` | `SalesChannelType.presale_cart` | a channel whose carts the shop's checkout serves |
| `src/pretix/presale/views/cart.py` | `start_cart_in_sales_channel`, `cart_sales_channel_identifier` | a shop page starts a cart in such a channel |
| `src/pretix/presale/utils.py` | `get_presale_sales_channel`, used by `_event_view` | the cart and checkout pages run in their cart's channel; the rest of the shop stays in `web` |
| `src/pretix/presale/middleware.py` | uses `get_presale_sales_channel` | as above |
| `src/pretix/base/models/orders.py` | `OrderPosition.blocked_display_reasons` | the shop names why a ticket is blocked, if a plugin says |
| `src/pretix/presale/templates/pretixpresale/event/fragment_cart.html` | shows those reasons | "Doorverkocht" instead of "This ticket is blocked." |

Everything else is new: `src/pretix/plugins/resale/`, `src/tests/plugins/resale/`
and this folder.

## Resale

`src/pretix/plugins/resale/`, a built-in plugin, turned on per event:

- **Selling:** the order page lets a ticket holder offer a paid, unused ticket
  (`order_info`), and withdraw the offer while no buyer holds it.
- **Buying:**
  - the event's resale page (`/<event>/doorverkoop/`) sells one resale product
    per ticket type, in the sales channel "resale", so the shop never lists them;
  - a resale product's quota is the number of offers that are not withdrawn;
  - when a product has no ticket on offer, the page has a waiting list for it,
    and pretix's waiting list emails the next person a link.
- **The hand-over:** once a resale order is paid, the oldest offer of its kind:
  - is blocked ("Doorverkocht"), still counting in the event's quotas;
  - is set to €0, with a €2 "Doorverkoopkosten" fee on the seller's order;
  - is refunded to the seller through the order's payments after the grace
    period (7 days).

  A failed refund is reported to the organiser. A paid resale order that finds
  no offer is cancelled and refunded.
- **Settings:** the control panel's event settings, "Ticket resale".

## Tools

- `nachtschaft/preview.sh start|stop|restart`: the preview at
  `http://10.1.2.10:8095/nachtschaft/dagschaft-2027/`. It runs a sold-out demo
  (`resale_demo`), and pretix is built from this checkout. Admin:
  `admin@nachtschaft.test` / `preview`.
- `nachtschaft/test.sh [pytest arguments]`: pretix's tests from this checkout
  against its built pretix, under eos's memory cap. By default it runs the
  resale tests and pretix's cart and checkout tests.
