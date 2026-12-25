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
`refund` pays it through pretix's automatic refunds, as `_try_auto_refund`
does, in three steps:

1. One transaction: the offer is taken under its row lock (skipped while
   another run holds it), then the seller's ticket and order. Still `sold`,
   due and owed (an organiser may have refunded by hand), with no refund
   made outside pretix waiting for the organiser on the order, it becomes
   `refunding` with the time, and the refunds are created from
   `propose_auto_refunds`. That commits before any money moves, so the
   record of each refund is there before the provider pays.
2. Outside any transaction, the provider runs each refund. A provider error
   marks that refund failed, as pretix does.
3. One transaction: under the offer's lock, refunds all in transit or done
   and adding up to the amount make it `refunded`, with the "refunded"
   email after the commit; anything else makes it `refund_failed`.

An offer a run finds `refunding` longer than `REFUND_MARGIN` is left from a
process that died, maybe after the provider paid: it is reported as
`refund_failed`, its refunds there for the organiser to check, and never
refunded again. A younger one is left alone, as its refund may be running.
A `refund_failed` offer is not retried, and each failure is reported once:
the seller's order logs `…refund_failed`, which notifies the organiser.

Every step has to commit for real, so `refund_due` and `refund` refuse to
run inside a caller's transaction."""
import logging
from decimal import Decimal

from django.db import transaction
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import Order, OrderPosition, OrderRefund
from pretix.base.payment import PaymentException
from pretix.helpers.database import OF_SELF

from ..models import ResaleOffer
from ..settings import MAIL_REFUNDED
from ..webhooks import REFUND_FAILED
from . import offers
from .handover import REFUND_MARGIN

logger = logging.getLogger(__name__)

PLUGIN = 'pretix.plugins.resale'
REFUNDED = PLUGIN + '.refunded'
COMMENT = 'Resale'
SUCCEEDED = (OrderRefund.REFUND_STATE_TRANSIT, OrderRefund.REFUND_STATE_DONE)
FAILED_LATER = (OrderRefund.REFUND_STATE_FAILED, OrderRefund.REFUND_STATE_CANCELED)

# Why a refund failed, in the log entry's data.
NOT_OWED = 'not_owed'
EXTERNAL_REFUND = 'external_refund'
LEFT_REFUNDING = 'left_refunding'
NO_FULL_PROPOSAL = 'no_full_proposal'
PROVIDER_FAILED = 'provider_failed'
NOT_COMPLETED = 'not_completed'
FAILED_LATER_REASON = 'failed_later'
ERROR = 'error'
# An error before any refund was made: the offer stays `sold` for the next run.
ERROR_RETRYING = 'error_retrying'


def _outside_transactions():
    """Raises RuntimeError inside a caller's atomic block, where nothing
    would commit before the money moves: a durable block refuses to nest."""
    with transaction.atomic(durable=True):
        pass


def _lock(pk, state, skip_locked=True):
    """The offer in `state`, its row locked, or None when its state moved on
    or, with `skip_locked`, another run holds it."""
    return ResaleOffer.objects.select_for_update(skip_locked=skip_locked, of=OF_SELF).select_related(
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


def _refund_ids(offer):
    return sorted(offer.refunds.values_list('pk', flat=True))


def _start(pk, now_dt):
    """Step 1: `sold` to `refunding`, with the refunds created, committed.
    Returns the refunds to run, or None."""
    with transaction.atomic(durable=True):
        offer = _lock(pk, ResaleOffer.STATE_SOLD)
        if offer is None or offer.refund_due is None or offer.refund_due > now_dt:
            return None
        # The ticket before the order, as the hand-over and a scan lock them.
        OrderPosition.all.select_for_update(of=OF_SELF).filter(pk=offer.position_id).first()
        order = Order.objects.select_for_update(of=OF_SELF).select_related('event').get(pk=offer.position.order_id)
        amount = offer.refund_amount
        if order.refunds.filter(state=OrderRefund.REFUND_STATE_EXTERNAL).exists():
            # Money the provider says has left already (a chargeback, a refund made in its dashboard). The
            # order's sums leave it out until the organiser has decided on it, so what is owed is not known.
            _fail(offer, EXTERNAL_REFUND)
            return None
        if order.pending_sum > -amount:
            _fail(offer, NOT_OWED, pending_sum=str(order.pending_sum))
            return None
        proposals = order.propose_auto_refunds(amount)
        proposed = sum(proposals.values(), Decimal('0.00'))
        if proposed != amount:
            _fail(offer, NO_FULL_PROPOSAL, 'proposed {}'.format(proposed))
            return None
        made = []
        for payment, value in proposals.items():
            r = order.refunds.create(
                payment=payment, source=OrderRefund.REFUND_SOURCE_ADMIN, state=OrderRefund.REFUND_STATE_CREATED,
                amount=value, comment=COMMENT, provider=payment.provider,
            )
            order.log_action('pretix.event.order.refund.created', {
                'local_id': r.local_id,
                'provider': r.provider,
            })
            made.append(r)
        offer.refunds.add(*made)
        offer.state = ResaleOffer.STATE_REFUNDING
        offer.refund_started = now_dt
        offer.save(update_fields=['state', 'refund_started'])
    return made


def _execute(made):
    """Step 2, outside any transaction: the provider runs each refund.
    Returns the errors, as text."""
    errors = []
    # A refusal does not stop the rest, as in pretix's _try_auto_refund: the
    # offer is then refund_failed with every refund listed.
    for r in made:
        try:
            r.payment_provider.execute_refund(r)
        except PaymentException as e:
            with transaction.atomic():
                r.state = OrderRefund.REFUND_STATE_FAILED
                r.save()
                r.order.log_action('pretix.event.order.refund.failed', {
                    'local_id': r.local_id,
                    'provider': r.provider,
                    'error': str(e),
                })
            errors.append(str(e))
        except Exception as e:
            # Not a refusal: the refund keeps its state for the organiser.
            logger.exception('The resale refund %s failed', r.full_id)
            errors.append('{}: {}'.format(type(e).__name__, e))
    return errors


def _finish(pk, errors):
    """Step 3: `refunded` when every refund is in transit or done and they
    add up to the amount, else `refund_failed`. Returns the refunded offer,
    or None."""
    with transaction.atomic(durable=True):
        offer = _lock(pk, ResaleOffer.STATE_REFUNDING, skip_locked=False)
        if offer is None:
            return None
        refunds = list(offer.refunds.all())
        ids = sorted(r.pk for r in refunds)
        if errors:
            _fail(offer, PROVIDER_FAILED, '; '.join(errors), refunds=ids)
            return None
        total = sum((r.amount for r in refunds), Decimal('0.00'))
        if total != offer.refund_amount or any(r.state not in SUCCEEDED for r in refunds):
            _fail(offer, NOT_COMPLETED, ', '.join('{} {}'.format(r.full_id, r.state) for r in refunds), refunds=ids)
            return None
        offer.state = ResaleOffer.STATE_REFUNDED
        offer.refunded_at = now()
        offer.save(update_fields=['state', 'refunded_at'])
        offer.position.order.log_action(REFUNDED, data=offers._log_data(offer, refunds=ids))
    return offer


def refund(offer, now_dt=None):
    """Refunds the `sold` offer's seller once it is due by `now_dt` (module
    docstring). Raises RuntimeError inside a caller's transaction; otherwise
    it never raises. A failure before any refund was made leaves the offer
    `sold` for the next run, reported once; after, it becomes
    `refund_failed`, reported once."""
    _outside_transactions()
    pk = offer.pk
    try:
        made = _start(pk, now_dt or now())
        if made is None:
            return
        done = _finish(pk, _execute(made))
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
    """An offer whose refund broke off. After its refunds were made it is
    reported now, not after the margin. Before, it is still `sold` and is
    retried by the next run: the failure is logged once per offer on the
    seller's order, which notifies the organiser, as the hand-over's
    `_log_failure` does; a repeat goes to the server log only."""
    detail = '{}: {}'.format(type(error).__name__, error)
    try:
        with transaction.atomic(durable=True):
            offer = _lock(pk, ResaleOffer.STATE_REFUNDING)
            if offer is not None:
                _fail(offer, ERROR, detail, refunds=_refund_ids(offer))
                return
            # Under the offer's lock, so two runs cannot both report it; one
            # that another run holds is that run's to report or retry.
            offer = _lock(pk, ResaleOffer.STATE_SOLD)
            if offer is None:
                return
            order = offer.position.order
            told = any(
                e.parsed_data.get('offer') == pk and e.parsed_data.get('reason') == ERROR_RETRYING
                for e in order.all_logentries().filter(action_type=REFUND_FAILED)
            )
            if told:
                logger.warning('The resale refund of offer %s failed again: %s', pk, detail)
                return
            _report(offer, ERROR_RETRYING, detail)
    except Exception:
        logger.exception('Could not report the failed resale refund of offer %s', pk)


def _report_left_refunding(event, now_dt):
    """Offers `refunding` since before the margin, left by a process that
    died: reported, not refunded again. A younger one may be refunding right
    now and is left alone."""
    left = ResaleOffer.objects.filter(
        event=event, state=ResaleOffer.STATE_REFUNDING, refund_started__lt=now_dt - REFUND_MARGIN,
    ).values_list('pk', flat=True)
    for pk in left:
        try:
            with transaction.atomic(durable=True):
                offer = _lock(pk, ResaleOffer.STATE_REFUNDING)
                if offer is not None:
                    _fail(offer, LEFT_REFUNDING, refunds=_refund_ids(offer))
        except Exception:
            logger.exception('Could not report the resale offer %s left refunding', pk)


def _report_failed_later(event):
    """`refunded` offers whose refund has since failed or been cancelled at
    the provider become `refund_failed`, reported once."""
    failed = {}
    for offer_pk, refund_pk in OrderRefund.objects.filter(
        resale_offers__event=event, resale_offers__state=ResaleOffer.STATE_REFUNDED, state__in=FAILED_LATER,
    ).values_list('resale_offers', 'pk'):
        failed.setdefault(offer_pk, []).append(refund_pk)
    for pk, refunds in sorted(failed.items()):
        try:
            with transaction.atomic(durable=True):
                offer = _lock(pk, ResaleOffer.STATE_REFUNDED)
                if offer is not None:
                    _fail(offer, FAILED_LATER_REASON, refunds=sorted(refunds))
        except Exception:
            logger.exception('Could not report the failed refund of resale offer %s', pk)


def refund_due(now_dt):
    """Refunds every `sold` offer whose grace days have passed by `now_dt`,
    each on its own, and reports offers left `refunding` and refunds that
    failed later. Raises RuntimeError inside a caller's transaction."""
    _outside_transactions()
    with scopes_disabled():
        for event in offers.resale_events():
            _report_left_refunding(event, now_dt)
            _report_failed_later(event)
            due = ResaleOffer.objects.filter(
                event=event, state=ResaleOffer.STATE_SOLD, refund_due__lte=now_dt,
            ).order_by('refund_due', 'pk')
            for offer in due:
                refund(offer, now_dt)
