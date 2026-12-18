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
"""The seller's refund: once the grace days after the sale have passed, the
seller gets the ticket's price minus the resale charge back.

The hand-over zeroed the sold ticket and added the charge as a fee, so the
seller's order owes the refund: its pending sum is the refund, negative.
`refund` pays it through pretix's automatic refunds in three steps:

1. Under the offer's row lock (skipped while another run holds it) and the
   seller's order's, the offer goes from `sold` to `refunding`, committed
   before any money moves. An order that no longer owes the refund (an
   organiser refunded by hand, say) makes it `refund_failed` instead.
2. In a second transaction that holds the offer's row lock again, the
   refunds are proposed, created and run, and the offer becomes `refunded`
   or `refund_failed`. While it moves money, another run skips the offer.
3. The "refunded" email follows the commit.

An offer a run finds in `refunding` and can lock is left from a process that
died after step 1, maybe after the provider accepted: it is reported as
`refund_failed`, never refunded again. A `refund_failed` offer is not
retried, and each failure is reported once: the seller's order logs
`…refund_failed`, which notifies the organiser."""
import logging
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import Event, LogEntry, Order, OrderRefund
from pretix.base.payment import PaymentException
from pretix.helpers.database import OF_SELF

from ..models import ResaleOffer
from ..settings import MAIL_REFUNDED
from ..webhooks import REFUND_FAILED
from . import offers

logger = logging.getLogger(__name__)

PLUGIN = 'pretix.plugins.resale'
REFUNDED = PLUGIN + '.refunded'
COMMENT = 'Resale'
SUCCEEDED = (OrderRefund.REFUND_STATE_TRANSIT, OrderRefund.REFUND_STATE_DONE)
FAILED_LATER = (OrderRefund.REFUND_STATE_FAILED, OrderRefund.REFUND_STATE_CANCELED)

# Why a refund failed, in the log entry's data.
NOT_OWED = 'not_owed'
LEFT_REFUNDING = 'left_refunding'
NO_FULL_PROPOSAL = 'no_full_proposal'
PROVIDER_FAILED = 'provider_failed'
NOT_COMPLETED = 'not_completed'
FAILED_LATER_REASON = 'failed_later'
ERROR = 'error'


class _Failed(Exception):
    def __init__(self, reason, detail=''):
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


def _lock(pk, state):
    """The offer in `state`, its row locked, or None when another run holds
    it or its state moved on."""
    return ResaleOffer.objects.select_for_update(skip_locked=True, of=OF_SELF).select_related(
        'position__order__event',
    ).filter(pk=pk, state=state).first()


def _report(offer, reason, detail='', **extra):
    """Logs the failure on the seller's order, which notifies the organiser."""
    order = offer.position.order
    data = offers._log_data(offer, reason=reason, **extra)
    if detail:
        data['error'] = detail
    order.log_action(REFUND_FAILED, data=data)


def _fail(offer, reason, detail='', **extra):
    offer.state = ResaleOffer.STATE_REFUND_FAILED
    offer.save(update_fields=['state'])
    _report(offer, reason, detail, **extra)


def _start(pk):
    """Step 1: `sold` to `refunding`, committed. Returns whether the money
    is to move."""
    with transaction.atomic():
        offer = _lock(pk, ResaleOffer.STATE_SOLD)
        if offer is None:
            return False
        # The offer before the order, as the hand-over locks them.
        order = Order.objects.select_for_update(of=OF_SELF).get(pk=offer.position.order_id)
        if order.pending_sum > -offer.refund_amount:
            _fail(offer, NOT_OWED, pending_sum=str(order.pending_sum))
            return False
        offer.state = ResaleOffer.STATE_REFUNDING
        offer.save(update_fields=['state'])
    return True


def _run(order, amount):
    """Proposes, creates and runs the refunds of `amount`, each as pretix's
    automatic refund does. Returns the refunds; raises _Failed unless every
    one ends in transit or done."""
    proposals = order.propose_auto_refunds(amount)
    if sum(proposals.values(), Decimal('0.00')) != amount:
        raise _Failed(NO_FULL_PROPOSAL, 'proposed {}'.format(sum(proposals.values(), Decimal('0.00'))))
    made = []
    for payment, value in proposals.items():
        with transaction.atomic():
            r = order.refunds.create(
                payment=payment, source=OrderRefund.REFUND_SOURCE_ADMIN, state=OrderRefund.REFUND_STATE_CREATED,
                amount=value, comment=COMMENT, provider=payment.provider,
            )
            order.log_action('pretix.event.order.refund.created', {
                'local_id': r.local_id,
                'provider': r.provider,
            })
        made.append(r)
        try:
            r.payment_provider.execute_refund(r)
        except PaymentException as e:
            with transaction.atomic():
                r.state = OrderRefund.REFUND_STATE_FAILED
                r.save()
                order.log_action('pretix.event.order.refund.failed', {
                    'local_id': r.local_id,
                    'provider': r.provider,
                    'error': str(e),
                })
            raise _Failed(PROVIDER_FAILED, str(e))
        r.refresh_from_db()
        if r.state not in SUCCEEDED:
            raise _Failed(NOT_COMPLETED, 'refund {} is {}'.format(r.full_id, r.state))
    return made


def _pay(pk):
    """Step 2: moves the money under the offer's lock. Returns the refunded
    offer, or None."""
    with transaction.atomic():
        offer = _lock(pk, ResaleOffer.STATE_REFUNDING)
        if offer is None:
            return None
        order = offer.position.order
        try:
            made = _run(order, offer.refund_amount)
        except _Failed as e:
            # The refunds made stay, with their states.
            _fail(offer, e.reason, e.detail)
            return None
        offer.state = ResaleOffer.STATE_REFUNDED
        offer.refunded_at = now()
        offer.save(update_fields=['state', 'refunded_at'])
        order.log_action(REFUNDED, data=offers._log_data(offer, refunds=[r.pk for r in made]))
    return offer


def refund(offer):
    """Refunds the `sold` offer's seller (module docstring). It never
    raises: a failure after the offer was taken makes it `refund_failed`,
    reported once."""
    pk = offer.pk
    try:
        if not _start(pk):
            return
        done = _pay(pk)
    except Exception as e:
        logger.exception('The resale refund of offer %s failed', pk)
        _fail_left(pk, e)
        return
    if done is not None:
        try:
            offers._send(done, MAIL_REFUNDED)
        except Exception:
            logger.exception('Could not email the seller of refunded resale offer %s', pk)


def _fail_left(pk, error):
    """An offer whose refund broke off: reported, unless it is still `sold`
    (no money moved, the next run tries again)."""
    try:
        with transaction.atomic():
            offer = _lock(pk, ResaleOffer.STATE_REFUNDING)
            if offer is not None:
                _fail(offer, ERROR, '{}: {}'.format(type(error).__name__, error))
    except Exception:
        logger.exception('Could not report the failed resale refund of offer %s', pk)


def _report_left_refunding(event):
    """Offers left `refunding` by a process that died: reported, not
    refunded again. One that a running refund holds is skipped."""
    for pk in ResaleOffer.objects.filter(event=event, state=ResaleOffer.STATE_REFUNDING).values_list('pk', flat=True):
        try:
            with transaction.atomic():
                offer = _lock(pk, ResaleOffer.STATE_REFUNDING)
                if offer is not None:
                    _fail(offer, LEFT_REFUNDING)
        except Exception:
            logger.exception('Could not report the resale offer %s left refunding', pk)


def _report_failed_later(event):
    """`refunded` offers whose refund has since failed or been cancelled at
    the provider become `refund_failed`, reported once."""
    order_type = ContentType.objects.get_for_model(Order)
    refunds_of = {}
    for entry in LogEntry.objects.filter(event=event, content_type=order_type, action_type=REFUNDED):
        data = entry.parsed_data
        if data.get('offer') is not None:
            refunds_of[data['offer']] = data.get('refunds', [])
    failed = set(OrderRefund.objects.filter(
        pk__in=[r for rs in refunds_of.values() for r in rs], state__in=FAILED_LATER,
    ).values_list('pk', flat=True))
    if not failed:
        return
    for pk, refunds in refunds_of.items():
        gone = sorted(failed.intersection(refunds))
        if not gone:
            continue
        try:
            with transaction.atomic():
                offer = _lock(pk, ResaleOffer.STATE_REFUNDED)
                if offer is not None:
                    _fail(offer, FAILED_LATER_REASON, refunds=gone)
        except Exception:
            logger.exception('Could not report the failed refund of resale offer %s', pk)


def refund_due(now_dt):
    """Refunds every `sold` offer whose grace days have passed by `now_dt`,
    each on its own, and reports offers left `refunding` and refunds that
    failed later."""
    with scopes_disabled():
        for event in Event.objects.filter(plugins__contains=PLUGIN):
            if PLUGIN not in event.get_plugins():
                continue
            _report_left_refunding(event)
            _report_failed_later(event)
            due = ResaleOffer.objects.filter(
                event=event, state=ResaleOffer.STATE_SOLD, refund_due__lte=now_dt,
            ).order_by('refund_due', 'pk')
            for offer in due:
                refund(offer)
