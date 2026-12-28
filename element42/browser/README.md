# Browser checks

Checks of the shop in a browser, against a running preview
(`element42/preview.sh`). Each runs under eos's memory cap through
`element42/browser-check.sh`, with `CHECK` naming the file here. None lets a
page submit a form or navigate by itself (PROCESS-6).

| Check | What it shows |
|---|---|
| `frame` | the frame: backdrop, form messages, footer, language menu, sending again after Back |
| `basket` | the basket changes in place |
| `amount` | a price the buyer chooses reserves only once its row counts a ticket |
| `own-amount` | a free price sold once per order is an amount field alone: empty it orders nothing, too low it says so and stays out of the basket |
| `choice` | a one-use voucher's products as radios |
| `shared` | a voucher's page: its rows share the voucher's uses as the counts change |
| `expiry` | the basket's time running out |
| `checkout` | the details and pay pages |
| `check` | every page at 390 and 1280 pixels: screenshots, axe, and without JavaScript |

The examples below use the preview's port from `PREVIEW_PORT` (the
redesign's preview uses 8097): set it once, as `export PREVIEW_PORT=8097`.

## Shared uses: `shared`

`shared` opens a voucher's page and counts its rows up and down: with the
voucher's four uses counted, no other row's + is enabled, and lowering a row
frees them again. It uses the demo's head-start link, DEMOLINK4, which no
cart holds:

```sh
CHECK=shared element42/browser-check.sh http://10.1.2.10:$PREVIEW_PORT/nachtschaft/headstart/
```

`VOUCHER=<code>` takes another voucher of four uses for two products or
more, with its event's URL. The demo's head start has no sale start; where a
preview gives it one, DEMOLINK4 is refused until then, and the voucher needs
to allow redeeming before the sale start.

## Every page: `check`

`check` opens each page of the demo (the organiser, the events before, at
the head start and open, the voucher link, the waiting list, the basket,
details and pay pages, and the four orders) at both widths. For each it
saves a screenshot, runs axe-core (no serious or critical violation), and
opens the page again without JavaScript: the page's main form and submit
button are there, and no control that shows with scripts is hidden without
them, but for the copy buttons, which need a script to copy.

It needs axe-core next to it and the demo's order links in a file:

```sh
nix-shell -p nodejs --run 'npm install --prefix element42/browser --no-save axe-core@4.10.2'
element42/preview.sh manage shell -c "
from django_scopes import scopes_disabled
from pretix.base.models import Order
with scopes_disabled():
    for o in Order.objects.filter(event__slug='open', code__startswith='DEM').order_by('code'):
        print(o.code, '/%s/%s/order/%s/%s/' % (o.event.organizer.slug, o.event.slug, o.code, o.secret))
" 2>/dev/null | grep '^DEM' > /tmp/orders.txt
ORDERS=/tmp/orders.txt CHECK=check \
  element42/browser-check.sh http://10.1.2.10:$PREVIEW_PORT/nachtschaft/
```

It prints one line per page, `ok` or `FAIL` with the problems, and ends with
the count of violations. The screenshots go to `element42/browser/shots/`,
or to the directory given after the URL; a `-nojs` screenshot shows each
page without JavaScript.

The basket behind the basket, details and pay pages is filled, and the
details sent, through the request API. The preview's plain http address
counts as a secure origin, as the shop's https address does, so the copy
buttons show as they will for buyers.
