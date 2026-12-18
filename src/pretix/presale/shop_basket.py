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
The basket as the shop shows it: in the header, in its pop-up, on its page and
folded on the pay step.

A line is what the buyer changes as one: the basket's positions of one product
or variation with the same voucher and date, as ``event.cart.set`` counts
them. pretix groups positions by price as well, so one line can join several
of its groups. Add-ons and bundled products are shown without buttons, as
their parent decides them; a seat has only a button that removes it.

An order's basket (``order_basket``) has the same shape without buttons: a
line per product, variation and date, with its count and total.
"""
import dataclasses
import sys
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import List, Optional, Tuple

from pretix.base.models import OrderFee
from pretix.presale.shop_products import _max_per_order, voucher_rooms


@dataclass
class BasketLine:
    name: str
    count: int
    total: Decimal
    subevent: object = None
    field: Optional[str] = None  # item_<id> or variation_<id>_<vid>; None when the line cannot be set
    voucher_code: str = ''
    price_field: Optional[str] = None
    price_input: Optional[Decimal] = None
    max: int = sys.maxsize
    # a seat's positions, or a line's on a basket without steppers, removed by event.cart.remove
    remove_ids: List[int] = dataclasses.field(default_factory=list)
    sub: bool = False  # an add-on or a bundled product
    # Free-price groups with different amounts: event.cart.set would give
    # them all one amount, so the line can only be removed.
    mixed_price: bool = False

    @property
    def less(self) -> int:
        return self.count - 1

    @property
    def more(self) -> int:
        return self.count + 1

    @property
    def can_add(self) -> bool:
        return self.count < self.max


@dataclass
class Basket:
    lines: List[BasketLine]
    fees: List[Tuple[str, Decimal]]
    total: Decimal
    net_total: Decimal
    tax_total: Decimal
    count: int
    seconds_left: int
    expires: Optional[datetime]
    # Payment methods already chosen for the cart, such as a gift card from the
    # voucher pop-up: (name, amount).
    payments: List[Tuple[str, Decimal]] = dataclasses.field(default_factory=list)
    # Whether its lines have count steppers (event.cart.set, in web). A cart started
    # in a channel with presale_cart has none, whatever page shows it: event.cart.set
    # would start a fresh web cart. Its lines are removed through event.cart.remove.
    steppers: bool = True

    @property
    def time_left(self) -> str:
        """The time left as m:ss, as countdown.js shows it."""
        return '%d:%02d' % divmod(self.seconds_left, 60)


def _name(pos) -> str:
    if pos.variation:
        return '%s · %s' % (pos.item.name, pos.variation.value)
    return str(pos.item.name)


def _fee_label(fee) -> str:
    if fee.fee_type == OrderFee.FEE_TYPE_OTHER and fee.description:
        return str(fee.description)
    return str(fee.get_fee_type_display())


def _cap_voucher_lines(event, cart_id, settable, vouchers):
    """A voucher's lines add no more than the voucher has left: its room
    (voucher_room: uses less orders, other baskets' unexpired lines and this
    basket's seats), less this basket's lines (event.cart.set refuses more)."""
    in_basket = {}
    for (_, _, code, _), line in settable.items():
        if code:
            in_basket[code] = in_basket.get(code, 0) + line.count
    by_pk = voucher_rooms(event, [vouchers[code] for code in in_basket], cart_id)
    rooms = {code: by_pk[vouchers[code].pk] for code in in_basket}
    for (_, _, code, _), line in settable.items():
        if code:
            left = max(rooms[code] - in_basket[code], 0)
            line.max = min(line.max, line.count + left)


def _has_steppers(request, cart_id) -> bool:
    """False for a cart started in a sales channel whose type has presale_cart (its session
    names the channel; see pretix.presale.views.cart.start_cart_in_sales_channel), on any
    page, the event page's header in web among them."""
    identifier = request.session.get('carts', {}).get(cart_id, {}).get('sales_channel')
    if not identifier:
        return True
    channel = request.event.organizer.sales_channels.filter(identifier=identifier).first()
    return not (channel and channel.type_instance.presale_cart is True)


def shop_basket(request, cart) -> Optional[Basket]:
    """The basket of ``CartMixin.get_cart()``, or None while it is empty."""
    groups = cart.get('positions') or []
    if not groups:
        return None
    net = request.event.settings.display_net_prices
    lines: List[BasketLine] = []
    settable = {}
    steppers = _has_steppers(request, groups[0].cart_id)
    vouchers = {}
    for pos in groups:
        total = pos.net_total if net else pos.total
        if pos.addon_to_id or pos.is_bundled:
            lines.append(BasketLine(name=_name(pos), count=pos.count, total=total, subevent=pos.subevent, sub=True))
            continue
        if pos.seat_id:
            lines.append(BasketLine(name='%s · %s' % (_name(pos), pos.seat), count=pos.count, total=total,
                                    subevent=pos.subevent, remove_ids=[pos.pk]))
            continue
        code = pos.voucher.code if pos.voucher_id else ''
        if code:
            vouchers[code.lower()] = pos.voucher
        key = (pos.item_id, pos.variation_id, code.lower(), pos.subevent_id)
        if key in settable:
            line = settable[key]
            if not steppers:
                line.remove_ids.append(pos.pk)
            line.count += pos.count
            line.total += total
            line.mixed_price = line.mixed_price or line.price_input != pos.custom_price_input
            continue
        suffix = '%d_%d' % (pos.item_id, pos.variation_id) if pos.variation_id else '%d' % pos.item_id
        line = BasketLine(
            name=_name(pos), count=pos.count, total=total, subevent=pos.subevent,
            field=('variation_%s' if pos.variation_id else 'item_%s') % suffix,
            voucher_code=code,
            price_field='price_%s' % suffix if pos.custom_price_input is not None else None,
            price_input=pos.custom_price_input,
            max=_max_per_order(request, pos.item),
        )
        if not steppers:
            line.remove_ids.append(pos.pk)
        settable[key] = line
        lines.append(line)
    _cap_voucher_lines(request.event, groups[0].cart_id, settable, vouchers)
    fees = [(_fee_label(f), f.net_value if net else f.value) for f in cart.get('fees', [])]
    left = (cart.get('minutes_left') or 0) * 60 + (cart.get('seconds_left') or 0)
    return Basket(
        lines=lines, fees=fees, total=cart['total'], net_total=cart['net_total'], tax_total=cart['tax_total'],
        count=cart['itemcount'], seconds_left=left, expires=cart.get('first_expiry'),
        payments=[(p['provider_name'], p['payment_amount']) for p in cart.get('current_selected_payments', [])],
        steppers=steppers,
    )


def order_basket(request, cart) -> Optional[Basket]:
    """The lines and total of an order's ``get_cart()``, to show, or None without positions."""
    groups = cart.get('positions') or []
    if not groups:
        return None
    net = request.event.settings.display_net_prices
    lines: List[BasketLine] = []
    seen = {}
    for pos in groups:
        total = pos.net_total if net else pos.total
        sub = bool(pos.addon_to_id or pos.is_bundled)
        key = (pos.item_id, pos.variation_id, pos.subevent_id, sub)
        if key in seen:
            seen[key].count += pos.count
            seen[key].total += total
            continue
        seen[key] = BasketLine(name=_name(pos), count=pos.count, total=total, subevent=pos.subevent, sub=sub)
        lines.append(seen[key])
    fees = [(_fee_label(f), f.net_value if net else f.value) for f in cart.get('fees', [])]
    return Basket(
        lines=lines, fees=fees, total=cart['total'], net_total=cart['net_total'], tax_total=cart['tax_total'],
        count=cart['itemcount'], seconds_left=0, expires=None,
    )
