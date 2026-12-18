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
# warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU Affero General Public License for more
# details.
#
# You should have received a copy of the GNU Affero General Public License along with this program.  If not, see
# <https://www.gnu.org/licenses/>.
#
"""The hand-over: a paid resale order takes over the oldest offers of its
resale products, or is cancelled and refunded when none is left.

Each resale ticket of the order takes the oldest offer of its product that
can still be sold. The seller's ticket is blocked, its price set to zero and
the resale charge stored with the offer added as a fee, through
`OrderChangeManager`, and the offer is sold to the buyer's ticket.

Locks, in order: the buyer's order row, the resale quotas (the
transaction's one `lock_objects` call, as the cart takes it), each offer's
row, the seller's ticket row (skipped while a scan holds it) and the
seller's order row (`OrderChangeManager`). The change of the seller's order
grows no quota, so `_SaleChange` takes no lock of its own: the event's
shared lock it would take is held already. A failure never reaches the
payment: it rolls back the hand-over's savepoint, is logged on the buyer's
order and is retried by `reconcile`."""
import logging
from contextvars import ContextVar
from datetime import timedelta
from decimal import Decimal
from functools import partial

from django.db import transaction
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django_scopes import scope, scopes_disabled

from pretix.base.i18n import language
from pretix.base.models import Event, Order, OrderFee, OrderPosition
from pretix.base.services.orders import (
    OrderChangeManager, OrderError, _cancel_order, _try_auto_refund,
)
from pretix.base.templatetags.money import money_filter
from pretix.helpers.database import OF_SELF

from ..models import ResaleAlert, ResaleOffer
from ..settings import MAIL_GONE, MAIL_SOLD, resale_item_ids
from ..webhooks import HANDOVER_FAILED, SOLD
from . import offers

logger = logging.getLogger(__name__)

PLUGIN = 'pretix.plugins.resale'
BOUGHT = PLUGIN + '.bought'
GONE = PLUGIN + '.gone'
FEE_INTERNAL_TYPE = 'resale'
RESALE_CHARGE = _('Resale charge')

# The seller's orders whose change the running hand-over makes: the
# order_changed receiver leaves them alone.
_own_changes = ContextVar('resale_handover_own_changes', default=frozenset())


def is_own_change(order):
    """Whether the change of `order` is the running hand-over's own."""
    return order.pk in _own_changes.get()


class _Gone(Exception):
    """A resale ticket of the order finds no offer left."""


class _SaleChange(OrderChangeManager):
    """The change of the seller's order. It blocks a ticket, zeroes its
    price and adds a fee, which grows no quota and no seat, so the only lock
    `OrderChangeManager` would take is the event's shared one, which the
    hand-over holds already: it takes none, and the transaction keeps its one
    `lock_objects` call."""

    def _create_locks(self):
        if any(d > 0 for d in self._quotadiff.values()) or any(d > 0 for d in self._seatdiff.values()):
            raise OrderError('The resale hand-over cannot grow a quota or take a seat.')


def _resale_positions(order):
    """The order's resale tickets, not cancelled."""
    ids = resale_item_ids(order.event)
    if not ids:
        return []
    return list(order.positions.filter(item_id__in=ids).select_related('item').order_by('positionid'))


def _handed_over(positions):
    """The IDs of the positions that are the buyer's ticket of an offer not
    withdrawn: their hand-over is done."""
    return set(
        ResaleOffer.objects.filter(buyer_position__in=positions)
        .exclude(state=ResaleOffer.STATE_WITHDRAWN)
        .values_list('buyer_position_id', flat=True)
    )


def _charge_tax_rule(event):
    """The resale charge's tax rule: the setting, else the event's default."""
    pk = event.settings.resale_charge_tax_rule
    rule = event.tax_rules.filter(pk=pk).first() if pk else None
    return rule or event.cached_default_tax_rule


def _sellable(seller):
    """Whether the seller's ticket, locked, can still be sold: its order
    paid, not cancelled, not blocked and not checked in."""
    return (
        Order.objects.filter(pk=seller.order_id, status=Order.STATUS_PAID).exists() and
        not seller.canceled and
        not seller.blocked and
        not seller.checkins.exists()
    )


def _take(position, buyer, taken):
    """The oldest offer of the ticket's resale product that can be sold to
    it, with the seller's ticket, both locked; or None. Offers of the
    buyer's own order and those `taken` already are left out."""
    candidates = list(
        ResaleOffer.objects.filter(resale_item_id=position.item_id, state=ResaleOffer.STATE_OFFERED)
        .exclude(position__order_id=buyer.pk)
        .exclude(pk__in=taken)
        .order_by('created', 'pk')
        .values_list('pk', flat=True)
    )
    for pk in candidates:
        offer = ResaleOffer.objects.select_for_update().filter(pk=pk, state=ResaleOffer.STATE_OFFERED).first()
        if offer is None:
            continue
        # A ticket being scanned holds its row: skip it rather than wait.
        seller = OrderPosition.all.select_for_update(of=OF_SELF, skip_locked=True).filter(
            pk=offer.position_id,
        ).first()
        if seller is None or not _sellable(seller):
            continue
        return offer, seller
    return None


def _sell(offer, seller, position, buyer):
    """Hands the seller's ticket over to the buyer's `position`."""
    event = buyer.event
    seller_order = Order.objects.get(pk=seller.order_id)
    ocm = _SaleChange(seller_order, notify=False, reissue_invoice=True)
    ocm.add_block(seller, offers.BLOCK_SOLD)
    ocm.change_price(seller, Decimal('0.00'))
    charge = seller.price - offer.refund_amount
    if charge > 0:
        with language(seller_order.locale, event.settings.region):
            description = str(RESALE_CHARGE)
        ocm.add_fee(OrderFee(
            fee_type=OrderFee.FEE_TYPE_OTHER, internal_type=FEE_INTERNAL_TYPE, description=description,
            value=charge, tax_rule=_charge_tax_rule(event),
        ))
    token = _own_changes.set(_own_changes.get() | {seller_order.pk})
    try:
        ocm.commit()
    finally:
        _own_changes.reset(token)

    offer.state = ResaleOffer.STATE_SOLD
    offer.sold_at = now()
    offer.buyer_position = position
    offer.refund_due = offer.sold_at + timedelta(days=event.settings.resale_grace_days)
    offer.save(update_fields=['state', 'sold_at', 'buyer_position', 'refund_due'])
    seller_order.log_action(SOLD, data=offers._log_data(
        offer, buyer_order=buyer.code, buyer_positionid=position.positionid,
    ))
    buyer.log_action(BOUGHT, data={
        'offer': offer.pk,
        'position': position.pk,
        'positionid': position.positionid,
        'resale_item': offer.resale_item_id,
        'seller_order': seller_order.code,
    })
    offers._send(offer, MAIL_SOLD)


def _drop_from_alert(buyer, items):
    """Takes the bought products off the buyer's alert; an alert left with
    none is deleted."""
    email = ResaleAlert.normalize_email(buyer.email or '')
    if not email:
        return
    for alert in ResaleAlert.objects.filter(event=buyer.event, email=email):
        alert.items.remove(*items)
        if not alert.items.exists():
            alert.delete()


def _take_offers(order):
    """The hand-over's work, in its savepoint. Raises _Gone when a resale
    ticket finds no offer left."""
    if not _resale_positions(order):
        return
    buyer = Order.objects.select_for_update(of=OF_SELF).get(pk=order.pk)
    if buyer.status != Order.STATUS_PAID:
        return
    positions = _resale_positions(buyer)
    items = {p.item_id: p.item for p in positions}
    offers.lock_quotas(items.values(), buyer.event)
    done = _handed_over(positions)
    todo = [p for p in positions if p.pk not in done]
    if not todo:
        return
    taken = []
    for position in todo:
        found = _take(position, buyer, taken)
        if found is None:
            raise _Gone()
        offer, seller = found
        _sell(offer, seller, position, buyer)
        taken.append(offer.pk)
    for item in items.values():
        offers.sync_quota(item, lock=False)
    _drop_from_alert(buyer, {p.item for p in todo})


def _log_failure(order, error):
    logger.exception('Resale hand-over for order %s failed', order.pk)
    try:
        order.log_action(HANDOVER_FAILED, data={'error': '{}: {}'.format(type(error).__name__, error)})
    except Exception:
        logger.exception('Could not log the failed resale hand-over for order %s', order.pk)


def hand_over(order):
    """Hands the resale tickets of the paid `order` over (module docstring).
    It never raises: a failure is logged on the order and notifies the
    organiser. When a ticket finds no offer left, nothing is handed over,
    and after the commit the whole order is cancelled and refunded."""
    try:
        with scope(organizer=order.event.organizer):
            try:
                with transaction.atomic():
                    _take_offers(order)
            except _Gone:
                transaction.on_commit(partial(_gone, order.pk))
    except Exception as e:
        _log_failure(order, e)


def _send_gone(order, amount):
    event = order.event
    subject, text = MAIL_GONE
    with language(order.locale, event.settings.region):
        order.send_mail(subject, text, {
            'event': event.name,
            'code': order.code,
            'amount': money_filter(amount, event.currency),
        })


def _gone(order_pk):
    """The buyer's ticket was gone: the whole order is cancelled and its
    payment refunded in full, with the "gone" email. Run after the commit,
    unless the order is no longer paid or a hand-over has since been made."""
    with scopes_disabled():
        order = Order.objects.select_related('event').get(pk=order_pk)
        try:
            with transaction.atomic():
                locked = Order.objects.select_for_update(of=OF_SELF).get(pk=order_pk)
                if locked.status != Order.STATUS_PAID or _handed_over(locked.positions.all()):
                    return
                amount = locked.payment_refund_sum
                _cancel_order(locked, send_mail=False)
            try:
                # pretix logs refund.requested itself when it cannot refund.
                _try_auto_refund(order_pk)
            except OrderError:
                logger.warning('The refund of resale order %s failed', order_pk)
            order = Order.objects.select_related('event').get(pk=order_pk)
            _send_gone(order, amount)
            order.log_action(GONE, data={'amount': str(amount)})
        except Exception as e:
            _log_failure(order, e)


def reconcile(now_dt):
    """Retries the hand-over of every paid resale ticket that is no offer's
    buyer's ticket: a failed hand-over, or a process that died before the
    "gone" cancel. Returns the number of orders retried. `now_dt` is the
    periodic run's time."""
    retried = 0
    with scopes_disabled():
        for event in Event.objects.filter(plugins__contains=PLUGIN):
            if PLUGIN not in event.get_plugins():
                continue
            ids = resale_item_ids(event)
            if not ids:
                continue
            done = ResaleOffer.objects.filter(event=event, buyer_position__isnull=False).exclude(
                state=ResaleOffer.STATE_WITHDRAWN,
            ).values('buyer_position_id')
            order_ids = set(
                OrderPosition.objects.filter(
                    order__event=event, order__status=Order.STATUS_PAID, item_id__in=ids,
                ).exclude(pk__in=done).values_list('order_id', flat=True)
            )
            for order in Order.objects.filter(pk__in=order_ids).select_related('event').order_by('pk'):
                hand_over(order)
                retried += 1
    return retried
