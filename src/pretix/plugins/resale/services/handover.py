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
can still be sold. An offer it meets whose ticket cannot (blocked, cancelled,
checked in, its order not paid, its price or product changed) is withdrawn after the
commit, whatever became of the hand-over; a ticket another change holds at
that moment is not taken for gone: the order stays paid for `reconcile`.
The seller's ticket is blocked, its price set to zero and
the resale charge stored with the offer added as a fee, through
`OrderChangeManager`, and the offer is sold to the buyer's ticket.

Locks, in order: the buyer's order row, the resale quotas (the
transaction's one `lock_objects` call, as the cart takes it), each offer's
row, the seller's ticket row (skipped while a scan holds it) and the
seller's order row (`_lock_offer`), each offer in its own savepoint.
The change of the seller's order grows no quota, so `_SaleChange` takes no
lock of its own: the event's shared lock it would take is held already.
Only orders of the resale channel are handed over. A failure never reaches the
payment: it rolls back the hand-over's savepoint, is logged on the buyer's
order, notifying the organiser once for each ticket, and is retried by
`reconcile`. A failure of one seller's order passes on to the next offer."""
import logging
from contextvars import ContextVar
from datetime import timedelta
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django_scopes import scope, scopes_disabled

from pretix.base.i18n import language
from pretix.base.models import (
    LogEntry, Order, OrderFee, OrderPayment, OrderPosition,
)
from pretix.base.services.orders import (
    OrderChangeManager, OrderError, _cancel_order, _try_auto_refund,
)
from pretix.base.templatetags.money import money_filter
from pretix.helpers.database import OF_SELF

from ..channels import IDENTIFIER as RESALE_CHANNEL
from ..models import ResaleAlert, ResaleOffer
from ..settings import MAIL_GONE, MAIL_SOLD
from ..webhooks import HANDOVER_FAILED, SOLD
from . import offers

logger = logging.getLogger(__name__)

PLUGIN = 'pretix.plugins.resale'
BOUGHT = PLUGIN + '.bought'
GONE = PLUGIN + '.gone'
REFUND_RETRIED = PLUGIN + '.refund_retried'
LATE_REFUNDED = PLUGIN + '.late_payment_refunded'
LATE_LEFT = PLUGIN + '.late_payment_left'
FEE_INTERNAL_TYPE = 'resale'
RESALE_CHARGE = _('Resale charge')
REFUND_REQUESTED = 'pretix.event.order.refund.requested'
ADDED_AFTER = 'A resale ticket added after the hand-over finds no offer.'
REFUND_MARGIN = timedelta(minutes=10)

# The steps a failure is logged for, once each.
STEP_HAND_OVER = 'hand_over'
STEP_SALE = 'sale'
STEP_ADDED_AFTER = 'added_after'
STEP_GONE = 'gone'
STEP_REFUND = 'refund'

# The seller's orders whose change the running hand-over makes: the
# order_changed receiver leaves them alone.
_own_changes = ContextVar('resale_handover_own_changes', default=frozenset())


def is_own_change(order):
    """Whether the change of `order` is the running hand-over's own."""
    return order.pk in _own_changes.get()


class _Gone(Exception):
    """A resale ticket of the order finds no offer left."""


class _Busy(Exception):
    """The only offers left are of tickets another change holds right now."""


# What `_lock_offer` finds instead of an offer it can sell.
_TICKET_HELD = object()
_UNSELLABLE = object()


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
    """The resale tickets of an order of the resale channel, not cancelled:
    those of a resale product (`resale_product_ids`), add-ons aside. Another
    product of the order has no offer to take and is left alone."""
    return list(order.positions.filter(
        addon_to__isnull=True, item_id__in=offers.resale_product_ids(order.event),
    ).select_related('item').order_by('positionid'))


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


def _candidates(position, buyer):
    """The offers of the ticket's resale product, oldest first, leaving out
    those of the buyer's own order and, for a real buyer, of test orders, or
    the reverse: (offer, seller's order) IDs."""
    return list(
        ResaleOffer.objects.filter(
            resale_item_id=position.item_id, state=ResaleOffer.STATE_OFFERED,
            position__order__testmode=buyer.testmode,
        )
        .exclude(position__order_id=buyer.pk)
        .order_by('created', 'pk')
        .values_list('pk', 'position__order_id')
    )


def _lock_ticket(pk):
    """The seller's ticket, locked, or None while another change holds it."""
    return OrderPosition.all.select_for_update(of=OF_SELF, skip_locked=True).filter(pk=pk).first()


def _lock_offer(pk):
    """The offer with the seller's ticket and order, all locked, when it
    can still be sold; else _TICKET_HELD while another change holds the
    ticket, _UNSELLABLE when the ticket cannot be sold, or None for an offer
    no longer open.

    The ticket is locked before the order and skipped while held: a scan
    holds the ticket, then the order (it touches it) and then waits on the
    resale quota, which the hand-over holds. The order is waited on, so a
    cancel that committed is seen and one that has not waits for the sale.
    A cancel that holds the order and waits on the ticket deadlocks with
    this wait. PostgreSQL ends one of the two. If it ends the hand-over, the
    offer's savepoint passes on to the next offer. With none left, the
    failure is logged and retried, not taken for "gone"."""
    offer = ResaleOffer.objects.select_for_update(of=OF_SELF).filter(pk=pk, state=ResaleOffer.STATE_OFFERED).first()
    if offer is None:
        return None
    seller = _lock_ticket(offer.position_id)
    if seller is None:
        return _TICKET_HELD
    seller_order = Order.objects.select_for_update(of=OF_SELF).select_related('event').get(pk=seller.order_id)
    # The offer's rule, on the rows as they are locked.
    seller.order = seller_order
    offer.position = seller
    if offers.unsellable_reason(offer) is not None:
        return _UNSELLABLE
    return offer, seller_order, seller


def _sell(offer, seller_order, seller, position, buyer):
    """Hands the seller's ticket over to the buyer's `position`."""
    event = buyer.event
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
    none is deleted. Run after the commit: the alert is locked while it is
    mailed (`offers.notify_alerts`), and that mail waits for the event and the
    ticket the hand-over holds."""
    email = ResaleAlert.normalize_email(buyer.email or '')
    if not email:
        return
    with scopes_disabled():
        alerts = ResaleAlert.objects.filter(event=buyer.event, email=email)
        for alert in alerts:
            alert.items.remove(*items)
        ResaleAlert.delete_all(alerts.filter(items__isnull=True))


def _hand_over_ticket(position, buyer, passed_over, unsellable):
    """Sells the buyer's ticket the oldest offer it can take. An offer whose
    locks or sale fail, in its own savepoint, is passed over and added to
    `passed_over` as (offer, seller's order, error); one whose ticket cannot
    be sold is added to `unsellable`. When no later offer is sold, the
    failure is raised, else _Busy when a ticket was only held, else _Gone."""
    error, held = None, False
    for pk, seller_order_pk in _candidates(position, buyer):
        try:
            with transaction.atomic():
                found = _lock_offer(pk)
                if isinstance(found, tuple):
                    _sell(*found, position, buyer)
            if isinstance(found, tuple):
                return
            if found is _TICKET_HELD:
                held = True
            elif found is _UNSELLABLE:
                unsellable.append(pk)
        except Exception as e:
            logger.warning('Resale offer %s could not be sold, trying the next', pk, exc_info=e)
            passed_over.append((pk, seller_order_pk, e))
            error = error or e
    if error is not None:
        raise error
    if held:
        raise _Busy()
    raise _Gone()


def _take_offers(order, passed_over, unsellable):
    """The hand-over's work, in its savepoint. Raises _Gone when a resale
    ticket finds no offer left."""
    if not _resale_positions(order):
        return
    buyer = Order.objects.select_for_update(of=OF_SELF).get(pk=order.pk)
    if buyer.status != Order.STATUS_PAID:
        return
    positions = _resale_positions(buyer)
    offers.lock_quotas({p.item_id: p.item for p in positions}.values(), buyer.event)
    done = _handed_over(positions)
    todo = [p for p in positions if p.pk not in done]
    if not todo:
        return
    for position in todo:
        _hand_over_ticket(position, buyer, passed_over, unsellable)
    # Only products an offer was just sold as: a ticket handed over before may
    # have been changed to one of the shop's, whose quota is not resale's.
    sold = {p.item_id: p.item for p in todo}
    for item in sold.values():
        offers.sync_quota(item, lock=False)
    transaction.on_commit(lambda: _drop_from_alert(buyer, sold.values()), robust=True)


def _waiting(order):
    """The IDs of the order's resale tickets whose hand-over is not done."""
    positions = _resale_positions(order)
    done = _handed_over(positions)
    return sorted(p.pk for p in positions if p.pk not in done)


def _log_failure(order, error, step, key=None):
    """Logs a failure on the order, which notifies the organiser, once for
    each kind of failure: its `step` (STEP_*) and `key`, the IDs it concerns
    (waiting tickets, an offer). When an earlier entry of the same step
    covers every ID of the key (for an empty key: when there is one), the
    failure goes to the server log only."""
    try:
        with scopes_disabled():
            key = sorted(key or [])
            told, any_told = set(), False
            for entry in order.all_logentries().filter(action_type=HANDOVER_FAILED):
                data = entry.parsed_data
                if data.get('step', STEP_HAND_OVER) == step:
                    any_told = True
                    told.update(data.get('positions', [])
                                if step in (STEP_HAND_OVER, STEP_ADDED_AFTER) else data.get('ids', []))
            if (told.issuperset(key) and key) or (any_told and not key):
                logger.warning('Resale step %s for order %s failed again: %s', step, order.pk, error)
                return
            logger.error('Resale step %s for order %s failed', step, order.pk, exc_info=error)
            data = {'step': step, 'error': '{}: {}'.format(type(error).__name__, error)}
            if step in (STEP_HAND_OVER, STEP_ADDED_AFTER):
                data['positions'] = key
            else:
                data['ids'] = key
            if step == STEP_SALE and key:
                data['offer'] = key[0]
            order.log_action(HANDOVER_FAILED, data=data)
    except Exception:
        logger.exception('Could not log the failed resale step %s for order %s', step, order.pk)


def _log_passed_over(passed_over):
    """Logs each offer passed over on its seller's order, once per offer."""
    for offer_pk, seller_order_pk, error in passed_over:
        try:
            with scopes_disabled():
                seller_order = Order.objects.select_related('event').get(pk=seller_order_pk)
        except Exception:
            logger.exception('Could not log the passed-over resale offer %s', offer_pk)
            continue
        _log_failure(seller_order, error, STEP_SALE, [offer_pk])


def hand_over(order):
    """Hands the resale tickets of the paid `order` over (module docstring),
    for an order of the resale channel only. It never raises: a failure is
    logged on the order and notifies the organiser; an offer passed over
    because its sale failed is logged on its seller's order. When a ticket
    finds no offer left, nothing is handed over, and after the commit the
    whole order is cancelled and refunded; when it finds only tickets held by
    another change, nothing is handed over and `reconcile` tries again.
    Offers met whose ticket cannot be sold are withdrawn after the commit,
    out of reach of the rollback."""
    passed_over, unsellable = [], []
    gone = False
    try:
        if order.sales_channel.identifier != RESALE_CHANNEL:
            return
        with scope(organizer=order.event.organizer):
            try:
                with transaction.atomic():
                    _take_offers(order, passed_over, unsellable)
            except _Gone:
                gone = True
            except _Busy:
                logger.info('Resale order %s waits: the tickets on offer are being changed', order.pk)
            finally:
                # Functions, not partials: Django names a robust callback
                # that fails by its __qualname__.
                if unsellable:
                    transaction.on_commit(lambda: offers.withdraw_unsellable(unsellable), robust=True)
            if gone:
                order_pk = order.pk
                transaction.on_commit(lambda: _gone(order_pk), robust=True)
    except Exception as e:
        try:
            with scopes_disabled():
                waiting = _waiting(order)
        except Exception:
            waiting = []
        _log_failure(order, e, STEP_HAND_OVER, waiting)
    _log_passed_over(passed_over)


def _send_gone(order, amount):
    event = order.event
    subject, text = MAIL_GONE
    with language(order.locale, event.settings.region):
        order.send_mail(subject, text, {
            'event': event.name,
            'code': order.code,
            'amount': money_filter(amount, event.currency),
        })


def _refund(order_pk):
    """Refunds the cancelled order's payment. pretix logs refund.requested
    itself when it cannot."""
    try:
        _try_auto_refund(order_pk)
    except OrderError:
        logger.warning('The refund of resale order %s failed', order_pk)


def _gone(order_pk):
    """The buyer's ticket was gone: the whole order is cancelled and its
    payment refunded in full, with the "gone" email. Run after the commit,
    unless the order is no longer paid or a hand-over has since been made.
    `…gone` is logged with the cancel, so a refund the process did not get
    to is found by `reconcile`."""
    with scopes_disabled():
        try:
            with transaction.atomic():
                locked = Order.objects.select_for_update(of=OF_SELF).select_related('event').get(pk=order_pk)
                if locked.status != Order.STATUS_PAID:
                    return
                if _handed_over(locked.positions.all()):
                    # The order already holds a handed-over ticket: it is
                    # not cancelled, the organiser decides.
                    _log_failure(locked, OrderError(ADDED_AFTER), STEP_ADDED_AFTER, _waiting(locked))
                    return
                amount = locked.payment_refund_sum
                _cancel_order(locked, send_mail=False)
                locked.log_action(GONE, data={'amount': str(amount)})
            _refund(order_pk)
            _send_gone(Order.objects.select_related('event').get(pk=order_pk), amount)
        except Exception as e:
            order = Order.objects.filter(pk=order_pk).first()
            if order is None:
                logger.exception('The resale "gone" step of order %s failed', order_pk)
            else:
                _log_failure(order, e, STEP_GONE)


def _unrefunded_gone(event, now_dt):
    """The event's cancelled resale orders logged `…gone` before the margin
    that hold no refund, no request for one and no retry: the process died
    between the cancel and the refund. A younger one may be refunding right now."""
    order_type = ContentType.objects.get_for_model(Order)
    logs = LogEntry.objects.filter(event=event, content_type=order_type)
    gone = logs.filter(action_type=GONE, datetime__lt=now_dt - REFUND_MARGIN).values('object_id')
    handled = logs.filter(action_type__in=(REFUND_REQUESTED, REFUND_RETRIED, LATE_REFUNDED)).values('object_id')
    return Order.objects.filter(
        event=event, status=Order.STATUS_CANCELED, sales_channel__identifier=RESALE_CHANNEL,
        pk__in=gone, refunds__isnull=True,
    ).exclude(pk__in=handled).distinct().select_related('event').order_by('pk')


def _retry_refund(order):
    """Refunds a "gone" order the process did not get to, once. Under the
    order's lock it checks again that there is no refund, no request for one,
    no earlier retry and something left to refund, and commits the
    `…refund_retried` marker. The provider's refund and the "gone" email
    follow outside that transaction, so a process that dies after the
    provider refunded is not refunded again. Returns 1 when it refunded."""
    try:
        with transaction.atomic():
            locked = Order.objects.select_for_update(of=OF_SELF).select_related('event').get(pk=order.pk)
            handled = locked.all_logentries().filter(
                action_type__in=(REFUND_REQUESTED, REFUND_RETRIED, LATE_REFUNDED),
            ).exists()
            if locked.refunds.exists() or handled or locked.pending_sum >= 0:
                return 0
            entry = locked.all_logentries().filter(action_type=GONE).first()
            amount = Decimal(entry.parsed_data.get('amount', '0'))
            locked.log_action(REFUND_RETRIED, data={'amount': str(amount)})
        _refund(order.pk)
        _send_gone(locked, amount)
    except Exception as e:
        _log_failure(order, e, STEP_REFUND)
    return 1


def reconcile(now_dt):
    """Retries the hand-over of every paid resale ticket that is no offer's
    buyer's ticket: a failed hand-over, one that met only tickets held by
    another change, or a process that died before the "gone" cancel. Also
    refunds a "gone" order the process died before refunding, once its
    `…gone` entry is older than `REFUND_MARGIN` before `now_dt`, the periodic
    run's time. Returns the number of orders retried."""
    retried = 0
    with scopes_disabled():
        for event in offers.resale_events():
            done = ResaleOffer.objects.filter(event=event, buyer_position__isnull=False).exclude(
                state=ResaleOffer.STATE_WITHDRAWN,
            ).values('buyer_position_id')
            order_ids = set(
                OrderPosition.objects.filter(
                    order__event=event, order__status=Order.STATUS_PAID,
                    order__sales_channel__identifier=RESALE_CHANNEL, addon_to__isnull=True,
                    item_id__in=offers.resale_product_ids(event),
                ).exclude(pk__in=done).values_list('order_id', flat=True)
            )
            for order in Order.objects.filter(pk__in=order_ids).select_related('event').order_by('pk'):
                hand_over(order)
                retried += 1
            for order in _unrefunded_gone(event, now_dt):
                retried += _retry_refund(order)
    return retried


def _paid_at(payment):
    """When the payment was confirmed: its date, else its creation."""
    return payment.payment_date or payment.created


def _gone_settled(order, logs, payments, now_dt):
    """Whether the "gone" path of the order has finished: every payment
    before the `…gone` entry has a refund row, or `…refund_retried` is
    logged, and the newest of the entry, the retry and the refund rows is
    older than `REFUND_MARGIN` before `now_dt` (a refund may be under way)."""
    gone = logs.filter(action_type=GONE).order_by('-datetime').first()
    if gone is None:
        return True
    retried = logs.filter(action_type=REFUND_RETRIED).order_by('-datetime').first()
    requested = logs.filter(action_type=REFUND_REQUESTED).order_by('-datetime').first()
    owned = {p.pk for p in payments}
    earlier = [
        p for p in order.payments.filter(state=OrderPayment.PAYMENT_STATE_CONFIRMED)
        if p.pk not in owned and _paid_at(p) <= gone.datetime
    ]
    # A refund the gone path could only request, or retried, is the organiser's or the retry's.
    handed = retried or requested
    if handed is None and any(not p.refunds.exists() for p in earlier):
        return False
    newest = max([gone.datetime] + [e.datetime for e in (retried, requested) if e] +
                 [r.created for p in earlier for r in p.refunds.all()])
    return newest < now_dt - REFUND_MARGIN


def _late_payments(order, logs, now_dt):
    """The payments of `order` the late run acts on: confirmed, with no
    refund pointing at them in any state (a failed or pending attempt belongs
    to the "gone" retry or the organiser), without a `…late_payment_refunded`
    marker and, on an order the hand-over cancelled as "gone", confirmed after
    that entry (the "gone" step refunds the earlier ones), and only once the
    "gone" path has settled (`_gone_settled`)."""
    marked = {entry.parsed_data.get('payment') for entry in logs.filter(action_type=LATE_REFUNDED)}
    gone = logs.filter(action_type=GONE).order_by('-datetime').first()
    payments = [
        p for p in order.payments.filter(state=OrderPayment.PAYMENT_STATE_CONFIRMED, refunds__isnull=True)
        if p.local_id not in marked and (gone is None or _paid_at(p) > gone.datetime)
    ]
    if payments and not _gone_settled(order, logs, payments, now_dt):
        return []
    return payments


def _leave_to_organiser(order, logs):
    """The order holds more unrefunded than its late payments, so a refund
    would pay out the rest too: it is left untouched, and the organiser is
    told once, by an entry on the order."""
    if not logs.filter(action_type=LATE_LEFT).exists():
        order.log_action(LATE_LEFT, data={'amount': str(order.payment_refund_sum)})
    logger.debug('Resale order %s has unrefunded payments besides its late ones: left to the organiser', order.pk)


def _refund_late(order, now_dt):
    """Refunds the late payments (`_late_payments`) of the expired or
    cancelled resale `order`: cancels the order when it is still open, marks
    each payment `…late_payment_refunded` (before the provider is called, so
    a retry never refunds twice), refunds and sends the "gone" email. When
    the refund fails, `_try_auto_refund` has logged `refund.requested`.

    The marker also keeps `_retry_refund` off the order, and the rules of
    `_late_payments` keep this off what the "gone" step and its retry own, so
    one payment is refunded by one of the two. When the order holds more
    unrefunded than its late payments, it is left to the organiser,
    untouched (`_leave_to_organiser`). Returns 1 when it handled the order
    (the refund made or requested), else 0."""
    try:
        with transaction.atomic():
            locked = Order.objects.select_for_update(of=OF_SELF).select_related('event').get(pk=order.pk)
            if locked.status not in (Order.STATUS_EXPIRED, Order.STATUS_CANCELED):
                return 0
            logs = locked.all_logentries()
            payments = _late_payments(locked, logs, now_dt)
            if not payments:
                return 0
            amount = sum(p.amount for p in payments)
            if locked.payment_refund_sum != amount:
                _leave_to_organiser(locked, logs)
                return 0
            if locked.status == Order.STATUS_EXPIRED:
                _cancel_order(locked, send_mail=False)
            for p in payments:
                locked.log_action(LATE_REFUNDED, data={'payment': p.local_id, 'amount': str(p.amount)})
        _refund(order.pk)
        _send_gone(locked, amount)
    except Exception as e:
        _log_failure(order, e, STEP_REFUND)
        return 0
    return 1


def _worth_locking(order, now_dt):
    """Whether the late run has anything to do for `order`, read without the
    lock (`_refund_late` reads again under it): late payments, and not an
    order already left to the organiser. The marker sits in the log entries'
    JSON text, so it and the "gone" entry's date are read here, from the
    candidates' own entries only, instead of in the candidate query."""
    logs = order.all_logentries()
    payments = _late_payments(order, logs, now_dt)
    if not payments:
        return False
    if order.payment_refund_sum != sum(p.amount for p in payments):
        return not logs.filter(action_type=LATE_LEFT).exists()
    return True


def refund_late_payments(now_dt):
    """Cancels and refunds the expired or cancelled resale orders that hold a
    late payment (`_late_payments`): a payment the resale channel refused
    (pretix's `confirm` leaves a cancelled order as it is). Orders of other
    channels are left alone, and so are orders with no such payment, which
    are never locked. Returns the number of orders handled."""
    handled = 0
    with scopes_disabled():
        for event in offers.resale_events():
            orders = Order.objects.filter(
                event=event, status__in=(Order.STATUS_EXPIRED, Order.STATUS_CANCELED),
                sales_channel__identifier=RESALE_CHANNEL,
                payments__state=OrderPayment.PAYMENT_STATE_CONFIRMED, payments__refunds__isnull=True,
            ).distinct().select_related('event').order_by('pk')
            for order in orders:
                if _worth_locking(order, now_dt):
                    handled += _refund_late(order, now_dt)
    return handled
