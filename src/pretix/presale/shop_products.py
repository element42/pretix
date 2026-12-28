#
# This file is part of Element42's modified version of pretix (Community Edition).
#
# Copyright (C) 2026 Element42
#
# This program is free software: you can redistribute it and/or modify it under the terms of the GNU Affero General
# Public License as published by the Free Software Foundation in version 3 of the License.
#
# ADDITIONAL TERMS APPLY: Pursuant to Section 7 of the GNU Affero General Public License, additional terms are
# applicable granting you additional permissions and placing additional restrictions on your usage of this software.
# Please refer to the pretix LICENSE file to obtain the full terms applicable to this work. If you did not receive
# this file, see <https://pretix.eu/about/en/license>.
#
# This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied
# warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU Affero General Public License for more
# details.
#
# You should have received a copy of the GNU Affero General Public License along with this program. If not, see
# <https://www.gnu.org/licenses/>.
#
"""
The event page's product rows: one per product, or per variation of a product,
with what the shop's row shows (the name, the price, the state or a stepper).

The states follow pretix's own listing (``fragment_availability.html``): the
voucher-only text, "not available yet", "not available any more", "sold out"
or "fully booked", and "reserved". A plugin's ``item_listing_overrides`` state
comes first and stops the row from being bought.

The stepper starts at the basket's count of that product, counting only what
the page sets: no add-on, nothing bundled and no seat, and on the event page
no voucher, on a voucher's page only that voucher's lines. A row
pretix shows as sold out stays buyable while the basket holds it, so the buyer
can lower or keep the count; its stepper then reaches no higher than that.
"""
import sys
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Tuple

from django.db.models import Count
from django.utils.timezone import now
from django.utils.translation import gettext as _

from pretix.base.models import CartPosition, Quota

CartKey = Tuple[int, Optional[int]]


def _stepper_positions(positions: Iterable[CartPosition], voucher=None) -> List[CartPosition]:
    voucher_id = voucher.pk if voucher else None
    return [
        p for p in positions
        if p.voucher_id == voucher_id and p.addon_to_id is None and not p.is_bundled and p.seat_id is None
    ]


def voucher_rooms(event, vouchers, cart_id) -> dict:
    """
    ``{voucher.pk: room}``, in one query: what a basket's stepper lines with each voucher may
    add up to, as the cart service counts it when the basket is set: the voucher's uses, less
    those in orders, less every unexpired line holding it but the basket's own stepper lines
    (a set replaces those). Other baskets' lines count, and so do the basket's own seats and
    add-ons.
    """
    vouchers = list(vouchers)
    held = dict(
        CartPosition.objects.filter(event=event, voucher__in=vouchers, expires__gte=now()).exclude(
            cart_id=cart_id, addon_to__isnull=True, is_bundled=False, seat__isnull=True,
        ).order_by().values_list('voucher').annotate(n=Count('pk'))
    )
    return {v.pk: max(v.max_usages - v.redeemed - held.get(v.pk, 0), 0) for v in vouchers}


def voucher_room(event, voucher, cart_id) -> int:
    """One voucher's :func:`voucher_rooms`."""
    return voucher_rooms(event, [voucher], cart_id)[voucher.pk]


def cart_quantities(positions: Iterable[CartPosition], voucher=None) -> Dict[CartKey, int]:
    """
    The basket's count per (item, variation), without add-on, bundled or seated lines: the lines
    without a voucher, or with ``voucher`` only when one is given.
    """
    counts: Dict[CartKey, int] = {}
    for p in _stepper_positions(positions, voucher):
        key = (p.item_id, p.variation_id)
        counts[key] = counts.get(key, 0) + 1
    return counts


def _cart_price_inputs(positions: Iterable[CartPosition], voucher=None) -> Dict[CartKey, Decimal]:
    """The amount the buyer entered for a free-price product already in the basket."""
    prices: Dict[CartKey, Decimal] = {}
    for p in _stepper_positions(positions, voucher):
        if p.custom_price_input is not None:
            prices.setdefault((p.item_id, p.variation_id), p.custom_price_input)
    return prices


@dataclass
class ProductRow:
    item: object
    var: object
    name: str
    description: str
    field: str
    price_field: str
    tax: object  # the TaxedPrice shown, for the tax note
    price: Decimal
    original: Optional[Decimal]
    amount: Optional[Decimal]  # the basket's own amount for a free price; nothing is suggested
    free_price: bool
    show_price: bool
    # A free price sold once per order, on the event page: an amount field alone, whose amount
    # is the order. Empty or zero, it orders nothing.
    amount_only: bool = False
    price_notes: List[str] = field(default_factory=list)
    state: Optional[str] = None
    buyable: bool = False
    waitinglist: bool = False
    # The page's own button offers the waiting list (nothing can be bought): the row has none.
    waitinglist_on_page: bool = False
    quota_left: Optional[int] = None
    count: int = 0
    max: Optional[int] = None
    # On a voucher's page: the row's limit before the voucher's uses are shared (stepper.js).
    own_max: Optional[int] = None
    min_per_order: Optional[int] = None

    @property
    def listed_as_out(self) -> bool:
        """
        Whether the row says why it cannot be bought: always without a waiting list, and with one
        the page's button offers, unless it is a free sign-up (which only exists to wait for).
        """
        return not self.waitinglist or (self.waitinglist_on_page and not self.shows_free)

    @property
    def out(self) -> bool:
        return not self.buyable and self.listed_as_out

    @property
    def shows_state(self) -> bool:
        return bool(self.state) and self.listed_as_out

    @property
    def waitinglist_button(self) -> bool:
        return self.waitinglist and not self.waitinglist_on_page

    @property
    def waitinglist_query(self) -> str:
        """The waiting list page's query for this product and variation."""
        if self.var:
            return '?item=%d&var=%d' % (self.item.pk, self.var.pk)
        return '?item=%d' % self.item.pk

    @property
    def shows_free(self) -> bool:
        """pretix's "free": a zero price, unless priced add-ons make up the price."""
        return not self.price and not (self.item.mandatory_priced_addons and not self.original)


def _amount(taxed, net: bool) -> Optional[Decimal]:
    if taxed is None:
        return None
    return taxed.net if net else taxed.gross


def _state(item, var, avail, priced: bool) -> Tuple[Optional[str], bool]:
    """pretix's words for a product that cannot be bought, and whether its waiting list applies."""
    reasons = {item.current_unavailability_reason, var.current_unavailability_reason if var else None}
    if 'require_voucher' in reasons:
        return _('Enter a voucher code below to buy this product.'), False
    if 'hidden_if_item_available' in reasons or 'available_from' in reasons:
        return _('Not available yet.'), False
    if 'available_until' in reasons:
        return _('Not available any more.'), False
    if avail <= Quota.AVAILABILITY_ORDERED:
        return (_('Sold out') if priced else _('Fully booked')), True
    if avail < Quota.AVAILABILITY_OK:
        return _('Reserved'), True
    return None, False


def _max_per_order(request, item) -> int:
    if request.sales_channel.type_instance.unlimited_items_per_order:
        return sys.maxsize
    return item.max_per_order or int(request.event.settings.max_items_per_order)


def _row(request, item, var, counts, price_inputs, allow_waitinglist: bool) -> ProductRow:
    event = request.event
    net = event.settings.display_net_prices
    source = var or item
    key = (item.pk, var.pk if var else None)
    listing = source.listing
    suffix = '%d_%d' % (item.pk, var.pk) if var else '%d' % item.pk

    row = ProductRow(
        item=item,
        var=var,
        name='%s · %s' % (item.name, var.value) if var else str(item.name),
        description=str((var.description if var else None) or item.description or ''),
        field=('variation_%s' if var else 'item_%s') % suffix,
        price_field='price_%s' % suffix,
        tax=source.display_price,
        price=_amount(source.display_price, net),
        original=_amount(getattr(source, 'original_price', None), net),
        amount=price_inputs.get(key),
        free_price=item.free_price,
        show_price=listing.get('show_price', True) is not False,
        price_notes=source.price_notes,
        count=counts.get(key, 0),
        min_per_order=item.min_per_order,
    )

    avail = source.cached_availability
    available = (
        avail[0] == Quota.AVAILABILITY_OK and not item.current_unavailability_reason
        and not (var and var.current_unavailability_reason)
    )
    if 'state' in listing:
        row.state = listing['state']
        return row

    if not available:
        priced = bool(row.tax.gross or (source.original_price.gross if source.original_price else None))
        row.state, offers_waitinglist = _state(item, var, avail[0], priced)
        row.waitinglist = offers_waitinglist and allow_waitinglist and item.allow_waitinglist
        if row.waitinglist and row.shows_free:
            # A free product's waiting list is a sign-up: no "free" to show.
            row.show_price = False
        # The basket's own lines can be what sold it out: they stay changeable.
        quota_only = not item.current_unavailability_reason and not (var and var.current_unavailability_reason)
        if not (quota_only and row.count):
            return row

    row.buyable = True
    order_max = source.order_max if available else 0
    limit = min(order_max + row.count, _max_per_order(request, item))
    row.max = None if limit >= sys.maxsize else limit
    if available and item.do_show_quota_left and avail[0] > 0 and avail[1] is not None:
        row.quota_left = avail[1]
    return row


def product_rows(request, items_by_category, positions, allow_waitinglist: bool, voucher=None, room=None):
    """
    ``[(category, [ProductRow])]`` for the event page, or for a voucher's page with ``voucher``,
    in pretix's order. ``room`` is the voucher's :func:`voucher_room`.
    """
    positions = list(positions)
    counts = cart_quantities(positions, voucher)
    price_inputs = _cart_price_inputs(positions, voucher)
    groups = []
    for category, items in items_by_category:
        rows = []
        for item in items:
            for var in (item.available_variations if item.has_variations else [None]):
                rows.append(_row(request, item, var, counts, price_inputs, allow_waitinglist))
        groups.append((category, rows))
    if voucher is None:
        net = request.event.settings.display_net_prices
        line_prices = {
            (p.item_id, p.variation_id): p.net_price if net else p.price for p in _stepper_positions(positions)
        }
        for _category, rows in groups:
            for row in rows:
                row.amount_only = row.buyable and row.free_price and row.item.max_per_order == 1
                if row.amount_only and row.count and row.amount is None:
                    # Put in the basket without an amount: the field shows what the line costs, as
                    # an empty one would take it out again.
                    row.amount = line_prices.get((row.item.pk, row.var.pk if row.var else None))
    else:
        # A voucher's uses are shared by its rows: together they add no more than it has left.
        left = max(room - sum(counts.values()), 0)
        for _category, rows in groups:
            for row in rows:
                if row.buyable:
                    row.own_max = row.max
                    row.max = row.count + left if row.max is None else min(row.max, row.count + left)
    return groups


def shop_rows_context(request, context, cart_namespace: str, positions, allow_waitinglist: bool, voucher=None,
                      room=None):
    """
    What a page with product rows adds to its context, from its ``items_by_category``: the rows,
    the basket's counts they start at, whether any can be bought or waited for, and the path of
    the checkout's start, where the form goes on to. On a voucher's page, ``voucher_uses`` is
    what its steppers share (stepper.js): ``room`` less the basket's lines with no stepper here.
    """
    from pretix.multidomain.urlreverse import eventreverse

    positions = list(positions)
    context['cart_quantities'] = cart_quantities(positions, voucher)
    context['product_rows'] = product_rows(
        request, context['items_by_category'], positions, allow_waitinglist, voucher, room
    )
    rows = [row for group in context['product_rows'] for row in group[1]]
    if voucher is not None:
        on_page = {(row.item.pk, row.var.pk if row.var else None) for row in rows if row.buyable}
        off_page = sum(n for key, n in context['cart_quantities'].items() if key not in on_page)
        context['voucher_uses'] = max(room - off_page, 0)
        # One use left for the page: its rows are a choice of one (shop/product.html), as
        # pretix's were. None left, held by the basket's lines this page does not show: say so.
        context['voucher_choice'] = context['voucher_uses'] == 1
        context['voucher_only_row'] = len([row for row in rows if row.buyable]) == 1
        context['voucher_full'] = context['voucher_uses'] == 0 and not any(
            n for key, n in context['cart_quantities'].items() if key in on_page)
    context['shop_any_buyable'] = any(row.buyable for row in rows)
    waiting = [row for row in rows if row.waitinglist] if allow_waitinglist else []
    context['shop_waitinglist'] = bool(waiting)
    # Nothing to buy: one button under the products offers the waiting list, straight to the
    # product's sign-up when there is one to wait for, else to the list's choice.
    if not context['shop_any_buyable']:
        for row in waiting:
            row.waitinglist_on_page = True
    context['shop_waitinglist_query'] = waiting[0].waitinglist_query if len(waiting) == 1 else ''
    checkout = eventreverse(request.event, 'presale:event.checkout.start',
                            kwargs={'cart_namespace': cart_namespace})
    if checkout.startswith('https:') or checkout.startswith('http:'):
        checkout = '/' + checkout.split('/', 3)[3]
    context['shop_checkout_path'] = checkout
