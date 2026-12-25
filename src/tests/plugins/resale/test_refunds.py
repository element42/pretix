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
"""The seller's refund: after the grace days, a sold ticket's seller gets
its price minus the resale charge back, once, or the organiser hears that
the refund failed."""
import json
import threading
import time
from datetime import timedelta
from decimal import Decimal

import pytest
from django.conf import settings as django_settings
from django.core import mail as djmail
from django.core.cache import cache
from django.db import connection, transaction
from django.utils import translation
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled
from tests.testdummy.payment import DummyPartialRefundablePaymentProvider

from pretix.base.models import (
    Event, Order, OrderFee, OrderPayment, OrderPosition, OrderRefund,
    Organizer,
)
from pretix.base.payment import PaymentException
from pretix.base.signals import periodic_task
from pretix.plugins.resale.channels import ensure_channel
from pretix.plugins.resale.models import ResaleOffer
from pretix.plugins.resale.services import refunds
from pretix.plugins.resale.services.offers import offer
from pretix.plugins.resale.services.refunds import refund, refund_due
from pretix.plugins.resale.settings import turn_on

PLUGIN = 'pretix.plugins.resale'
REFUND_FAILED = PLUGIN + '.refund_failed'
SELLER_PROVIDER = 'testdummy_partialrefund'
BUYER_PROVIDER = 'testdummy_fullrefund'
REFUNDED_SUBJECT = 'Your refund for the resold ticket for Dummy'


def LATER():
    """A run past the seven grace days."""
    return now() + timedelta(days=8)


@pytest.fixture
def organizer():
    return Organizer.objects.create(name='Dummy', slug='dummy')


@pytest.fixture
def event(organizer):
    with scopes_disabled():
        e = Event.objects.create(
            organizer=organizer, name='Dummy', slug='dummy', date_from=now() + timedelta(days=30), live=True,
            presale_start=now() - timedelta(days=1), plugins=PLUGIN + ',tests.testdummy',
        )
    turn_on(e)
    return e


@pytest.fixture(autouse=True)
def organizer_scope(organizer):
    with scope(organizer=organizer):
        yield


@pytest.fixture
def ticket(event):
    return event.items.create(name='Beats only', default_price=Decimal('19.50'), admission=True)


@pytest.fixture
def early_bird(event):
    return event.items.create(name='Beats only (early bird)', default_price=Decimal('17.50'), admission=True)


@pytest.fixture
def resale_item(event, ticket, early_bird):
    item = event.items.create(name='Beats only (resale)', default_price=Decimal('19.50'), admission=True,
                              all_sales_channels=False)
    item.limit_sales_channels.add(ensure_channel(event.organizer))
    event.quotas.create(name='Resale', size=0).items.add(item)
    event.settings.resale_map = json.dumps({str(ticket.pk): item.pk, str(early_bird.pk): item.pk})
    return item


@pytest.fixture
def provider(monkeypatch):
    """The sellers' payment provider: `execute_refund` marks the refund
    done, or raises for the order codes in `fail`, or leaves it in transit
    for those in `transit`. `calls` lists the order codes it ran for."""
    class Stub:
        fail = set()
        transit = set()
        calls = []

    def execute_refund(self, refund):
        Stub.calls.append(refund.order.code)
        if refund.order.code in Stub.fail:
            raise PaymentException('declined')
        if refund.order.code in Stub.transit:
            refund.state = OrderRefund.REFUND_STATE_TRANSIT
            refund.save(update_fields=['state'])
            return
        refund.done()

    monkeypatch.setattr(DummyPartialRefundablePaymentProvider, 'execute_refund', execute_refund)
    return Stub


def reload(obj):
    return type(obj).objects.get(pk=obj.pk)


def sold(event, item, resale_item, code, price=Decimal('19.50'), service_fee=Decimal('1.50'), payments=None):
    """A seller's ticket, paid with its service fee and sold through a paid
    resale order. `payments` are (provider, amount) pairs, by default one
    refundable payment of the whole."""
    total = price + service_fee
    seller = Order.objects.create(
        code=code, event=event, email='{}@example.org'.format(code.lower()), status=Order.STATUS_PAID,
        datetime=now(), expires=now() + timedelta(days=1), total=total, locale='en',
        sales_channel=event.organizer.sales_channels.get(identifier='web'),
    )
    position = OrderPosition.objects.create(order=seller, item=item, price=price)
    if service_fee:
        seller.fees.create(fee_type=OrderFee.FEE_TYPE_SERVICE, value=service_fee)
    for provider_, amount in payments or [(SELLER_PROVIDER, total)]:
        seller.payments.create(provider=provider_, amount=amount, state=OrderPayment.PAYMENT_STATE_CONFIRMED)
    o = offer(position)

    ensure_channel(event.organizer)
    buyer = Order.objects.create(
        code='B' + code, event=event, email='buyer@example.org', status=Order.STATUS_PENDING, datetime=now(),
        expires=now() + timedelta(days=1), total=Decimal('19.50'), locale='en',
        sales_channel=event.organizer.sales_channels.get(identifier='resale'),
    )
    OrderPosition.objects.create(order=buyer, item=resale_item, price=Decimal('19.50'))
    buyer.payments.create(provider=BUYER_PROVIDER, amount=buyer.total, state=OrderPayment.PAYMENT_STATE_CREATED)
    buyer.payments.get().confirm()
    o = reload(o)
    assert o.state == ResaleOffer.STATE_SOLD
    return o


def seller_order(o):
    return Order.objects.get(pk=OrderPosition.all.get(pk=o.position_id).order_id)


def failures(o):
    return seller_order(o).all_logentries().filter(action_type=REFUND_FAILED)


def refunded_mails():
    return [m for m in djmail.outbox if m.subject == REFUNDED_SUBJECT]


@pytest.mark.django_db
def test_refund_waits_for_the_grace_days(event, ticket, resale_item, provider):
    o = sold(event, ticket, resale_item, 'SELL1')
    refund_due(now() + timedelta(days=6))
    assert reload(o).state == ResaleOffer.STATE_SOLD
    assert not seller_order(o).refunds.exists()

    refund_due(LATER())
    o = reload(o)
    assert o.state == ResaleOffer.STATE_REFUNDED
    assert o.refunded_at is not None
    assert seller_order(o).refunds.get().state == OrderRefund.REFUND_STATE_DONE


@pytest.mark.django_db
def test_refund_pays_price_minus_charge_not_the_service_fee(event, ticket, early_bird, resale_item, provider):
    full = sold(event, ticket, resale_item, 'SELL1')
    early = sold(event, early_bird, resale_item, 'SELL2', price=Decimal('17.50'))
    refund_due(LATER())
    for o, amount in ((full, Decimal('17.50')), (early, Decimal('15.50'))):
        assert reload(o).state == ResaleOffer.STATE_REFUNDED
        order = seller_order(o)
        r = order.refunds.get()
        assert r.amount == amount
        assert r.source == OrderRefund.REFUND_SOURCE_ADMIN
        assert r.comment == 'Resale'
        assert r.provider == SELLER_PROVIDER
        # The service fee and the resale charge stay paid.
        assert order.pending_sum == Decimal('0.00')
        assert order.payment_refund_sum == Decimal('3.50')


@pytest.mark.django_db
def test_successful_refund_emails_the_seller(event, ticket, resale_item, provider):
    o = sold(event, ticket, resale_item, 'SELL1')
    djmail.outbox = []
    refund_due(LATER())
    refund_due(LATER())
    mails = refunded_mails()
    assert len(mails) == 1
    assert mails[0].to == ['sell1@example.org']
    assert '17.50' in mails[0].body
    assert seller_order(o).all_logentries().filter(action_type=PLUGIN + '.refunded').count() == 1


@pytest.mark.django_db
def test_failed_refund_is_reported_once_and_not_retried(event, ticket, resale_item, provider):
    o = sold(event, ticket, resale_item, 'SELL1')
    provider.fail.add('SELL1')
    djmail.outbox = []
    refund_due(LATER())
    refund_due(LATER())
    assert reload(o).state == ResaleOffer.STATE_REFUND_FAILED
    assert provider.calls == ['SELL1']
    assert seller_order(o).refunds.get().state == OrderRefund.REFUND_STATE_FAILED
    entry = failures(o).get()
    assert entry.parsed_data['reason'] == 'provider_failed'
    assert 'declined' in entry.parsed_data['error']
    assert entry.notification_type is not None
    with translation.override('en'):
        assert str(entry.display()) == 'Resale: the refund failed.'
    assert refunded_mails() == []


@pytest.mark.django_db
def test_refused_refund_does_not_stop_the_other_refunds_of_the_offer(event, ticket, resale_item, provider,
                                                                     monkeypatch):
    """Two payments, two refunds: one refused, the other paid. As pretix's
    own automatic refund does, both run; the offer is refund_failed with
    both refunds linked and listed."""
    o = sold(event, ticket, resale_item, 'SELL1',
             payments=[(SELLER_PROVIDER, Decimal('10.00')), (SELLER_PROVIDER, Decimal('11.00'))])

    def execute_refund(self, r):
        provider.calls.append(r.amount)
        if r.payment.amount == Decimal('11.00'):
            raise PaymentException('declined')
        r.done()

    monkeypatch.setattr(DummyPartialRefundablePaymentProvider, 'execute_refund', execute_refund)
    refund_due(LATER())
    o = reload(o)
    assert o.state == ResaleOffer.STATE_REFUND_FAILED
    assert len(provider.calls) == 2
    made = list(seller_order(o).refunds.order_by('pk'))
    assert sorted(r.state for r in made) == [OrderRefund.REFUND_STATE_DONE, OrderRefund.REFUND_STATE_FAILED]
    assert sum(r.amount for r in made) == Decimal('17.50')
    assert sorted(o.refunds.values_list('pk', flat=True)) == [r.pk for r in made]
    entry = failures(o).get()
    assert entry.parsed_data['reason'] == 'provider_failed'
    assert entry.parsed_data['refunds'] == [r.pk for r in made]


@pytest.mark.django_db
def test_partial_proposal_counts_as_failed(event, ticket, resale_item, provider):
    # Only 5.00 of the 17.50 can go back automatically: nothing is refunded.
    o = sold(event, ticket, resale_item, 'SELL1',
             payments=[(SELLER_PROVIDER, Decimal('5.00')), ('manual', Decimal('16.00'))])
    refund_due(LATER())
    assert reload(o).state == ResaleOffer.STATE_REFUND_FAILED
    assert not seller_order(o).refunds.exists()
    assert provider.calls == []
    assert failures(o).get().parsed_data['reason'] == 'no_full_proposal'


@pytest.mark.django_db
def test_one_failing_offer_does_not_stop_the_others(event, ticket, resale_item, provider):
    first = sold(event, ticket, resale_item, 'SELL1')
    second = sold(event, ticket, resale_item, 'SELL2')
    provider.fail.add('SELL1')
    refund_due(LATER())
    assert reload(first).state == ResaleOffer.STATE_REFUND_FAILED
    assert reload(second).state == ResaleOffer.STATE_REFUNDED
    assert seller_order(second).refunds.get().amount == Decimal('17.50')


@pytest.mark.django_db
def test_error_before_any_refund_leaves_the_offer_for_the_next_run(event, ticket, resale_item, provider,
                                                                   monkeypatch):
    """An error before a refund was made moves no money: the offer stays
    sold for the next run, and the next offer is refunded. The failure is
    logged on the seller's order and notifies the organiser, once across
    runs."""
    first = sold(event, ticket, resale_item, 'SELL1')
    second = sold(event, ticket, resale_item, 'SELL2')
    real = Order.propose_auto_refunds

    def propose(self, amount, payments=None):
        if self.code == 'SELL1':
            raise RuntimeError('boom')
        return real(self, amount, payments)

    monkeypatch.setattr(Order, 'propose_auto_refunds', propose)
    refund_due(LATER())
    refund_due(LATER())
    assert reload(first).state == ResaleOffer.STATE_SOLD
    assert not seller_order(first).refunds.exists()
    entry = failures(first).get()
    assert entry.parsed_data['reason'] == 'error_retrying'
    assert entry.parsed_data['offer'] == first.pk
    with translation.override('en'):
        assert str(entry.display()) == 'Resale: the refund could not start and will be retried.'
    assert 'boom' in entry.parsed_data['error']
    assert entry.notification_type is not None
    assert reload(second).state == ResaleOffer.STATE_REFUNDED
    assert not failures(second).exists()

    monkeypatch.undo()
    monkeypatch.setattr(DummyPartialRefundablePaymentProvider, 'execute_refund', lambda self, r: r.done())
    refund_due(LATER())
    assert reload(first).state == ResaleOffer.STATE_REFUNDED


@pytest.mark.django_db
def test_provider_error_that_is_no_refusal_is_reported(event, ticket, resale_item, provider, monkeypatch):
    first = sold(event, ticket, resale_item, 'SELL1')
    second = sold(event, ticket, resale_item, 'SELL2')

    def execute_refund(self, r):
        if r.order.code == 'SELL1':
            raise RuntimeError('boom')
        r.done()

    monkeypatch.setattr(DummyPartialRefundablePaymentProvider, 'execute_refund', execute_refund)
    refund_due(LATER())
    assert reload(first).state == ResaleOffer.STATE_REFUND_FAILED
    entry = failures(first).get()
    assert 'boom' in entry.parsed_data['error']
    # The refund made stays, for the organiser to check at the provider.
    r = seller_order(first).refunds.get()
    assert r.state == OrderRefund.REFUND_STATE_CREATED
    assert entry.parsed_data['refunds'] == [r.pk]
    assert reload(second).state == ResaleOffer.STATE_REFUNDED


@pytest.mark.django_db
def test_refund_is_committed_before_the_provider_runs(event, ticket, resale_item, provider, monkeypatch):
    """The provider runs outside any transaction, after the refund and the
    `refunding` state are recorded."""
    o = sold(event, ticket, resale_item, 'SELL1')
    seen = []

    def execute_refund(self, r):
        seen.append((
            [a for a in connection.atomic_blocks if not a._from_testcase],
            ResaleOffer.objects.get(pk=o.pk).state,
            OrderRefund.objects.get(pk=r.pk).state,
        ))
        r.done()

    monkeypatch.setattr(DummyPartialRefundablePaymentProvider, 'execute_refund', execute_refund)
    at = LATER()
    refund_due(at)
    assert seen == [([], ResaleOffer.STATE_REFUNDING, OrderRefund.REFUND_STATE_CREATED)]
    o = reload(o)
    assert o.state == ResaleOffer.STATE_REFUNDED
    assert list(o.refunds.all()) == list(seller_order(o).refunds.all())
    # The run's own time, the one the margin is measured against.
    assert o.refund_started == at


@pytest.mark.django_db
def test_hand_refunded_order_is_not_refunded_again(event, ticket, resale_item, provider):
    o = sold(event, ticket, resale_item, 'SELL1')
    order = seller_order(o)
    order.refunds.create(
        payment=order.payments.get(), source=OrderRefund.REFUND_SOURCE_ADMIN, state=OrderRefund.REFUND_STATE_DONE,
        amount=Decimal('17.50'), provider=SELLER_PROVIDER,
    )
    refund_due(LATER())
    refund_due(LATER())
    assert reload(o).state == ResaleOffer.STATE_REFUND_FAILED
    assert order.refunds.count() == 1
    assert provider.calls == []
    entry = failures(o).get()
    assert entry.parsed_data['reason'] == 'not_owed'
    assert entry.notification_type is not None


@pytest.mark.django_db
def test_offer_left_refunding_is_reported_not_retried(event, ticket, resale_item, provider):
    """A process died after the offer became `refunding`, maybe after the
    provider accepted: the next run reports it and moves no money."""
    o = sold(event, ticket, resale_item, 'SELL1')
    started = now()
    ResaleOffer.objects.filter(pk=o.pk).update(
        state=ResaleOffer.STATE_REFUNDING, refund_started=started, refund_due=started - timedelta(days=1),
    )
    # Younger than the margin, the refund may be running: left alone.
    refund_due(started + timedelta(minutes=9))
    assert reload(o).state == ResaleOffer.STATE_REFUNDING
    assert not failures(o).exists()

    refund_due(started + timedelta(minutes=11))
    refund_due(started + timedelta(minutes=12))
    assert reload(o).state == ResaleOffer.STATE_REFUND_FAILED
    assert not seller_order(o).refunds.exists()
    assert provider.calls == []
    assert failures(o).get().parsed_data['reason'] == 'left_refunding'


@pytest.mark.django_db
def test_refund_failing_at_the_provider_later_is_reported(event, ticket, resale_item, provider):
    o = sold(event, ticket, resale_item, 'SELL1')
    provider.transit.add('SELL1')
    djmail.outbox = []
    refund_due(LATER())
    assert reload(o).state == ResaleOffer.STATE_REFUNDED
    assert len(refunded_mails()) == 1
    assert not failures(o).exists()

    r = seller_order(o).refunds.get()
    r.state = OrderRefund.REFUND_STATE_FAILED
    r.save()
    refund_due(LATER())
    refund_due(LATER())
    assert reload(o).state == ResaleOffer.STATE_REFUND_FAILED
    assert provider.calls == ['SELL1']
    entry = failures(o).get()
    assert entry.parsed_data['reason'] == 'failed_later'
    assert entry.parsed_data['refunds'] == [r.pk]


@pytest.mark.django_db
def test_refund_left_in_created_counts_as_failed(event, ticket, resale_item, provider, monkeypatch):
    o = sold(event, ticket, resale_item, 'SELL1')
    monkeypatch.setattr(DummyPartialRefundablePaymentProvider, 'execute_refund', lambda self, refund: None)
    refund_due(LATER())
    assert reload(o).state == ResaleOffer.STATE_REFUND_FAILED
    assert failures(o).get().parsed_data['reason'] == 'not_completed'


@pytest.mark.django_db
def test_periodic_task_refunds_due_offers(event, ticket, resale_item, provider):
    o = sold(event, ticket, resale_item, 'SELL1')
    ResaleOffer.objects.filter(pk=o.pk).update(refund_due=now() - timedelta(minutes=1))
    cache.clear()
    periodic_task.send(sender=None)
    assert reload(o).state == ResaleOffer.STATE_REFUNDED


@pytest.mark.django_db
def test_periodic_task_refunds_with_the_plugin_unticked(event, ticket, resale_item, provider):
    o = sold(event, ticket, resale_item, 'SELL1')
    ResaleOffer.objects.filter(pk=o.pk).update(refund_due=now() - timedelta(minutes=1))
    event.plugins = 'tests.testdummy'
    event.save()
    cache.clear()
    periodic_task.send(sender=None)
    assert reload(o).state == ResaleOffer.STATE_REFUNDED


@pytest.mark.django_db
def test_periodic_task_never_raises(event, ticket, resale_item, provider, monkeypatch):
    def broken(now_dt):
        raise RuntimeError('boom')

    monkeypatch.setattr(refunds, 'refund_due', broken)
    cache.clear()
    periodic_task.send(sender=None)


@pytest.mark.django_db(transaction=True)
def test_refund_refuses_to_run_inside_a_transaction(event, ticket, resale_item, provider):
    """Nothing would commit before the money moves: inside a caller's
    transaction, refund_due and refund raise and change nothing."""
    with scopes_disabled():
        o = sold(event, ticket, resale_item, 'SELL1')
        ResaleOffer.objects.filter(pk=o.pk).update(refund_due=now() - timedelta(minutes=1))
        with transaction.atomic():
            with pytest.raises(RuntimeError):
                refund_due(now())
            with pytest.raises(RuntimeError):
                refund(reload(o))
        assert reload(o).state == ResaleOffer.STATE_SOLD
        assert not seller_order(o).refunds.exists()
        assert provider.calls == []

        refund_due(now())
        assert reload(o).state == ResaleOffer.STATE_REFUNDED


# Concurrency, on PostgreSQL

HOLD = 1.5


def due_now(o):
    ResaleOffer.objects.filter(pk=o.pk).update(refund_due=now() - timedelta(minutes=1))


def race(first_hold):
    """Runs refund_due(now()) twice: the second run starts once the first
    has reached `first_hold`. Returns the errors."""
    errors = []

    def run():
        try:
            refund_due(now())
        except Exception as e:
            errors.append(e)
        finally:
            connection.close()

    first = threading.Thread(target=run)
    first.start()
    assert first_hold.wait(30), 'the first run never reached its hold'
    second = threading.Thread(target=run)
    second.start()
    for t in (first, second):
        t.join(30)
    assert not first.is_alive() and not second.is_alive()
    return errors


def assert_refunded_once(o, provider):
    with scopes_disabled():
        assert reload(o).state == ResaleOffer.STATE_REFUNDED
        assert seller_order(o).refunds.count() == 1
        assert provider.calls == ['SELL1']
        assert not failures(o).exists()


@pytest.mark.django_db(transaction=True)
def test_race_two_runs_refund_once(event, ticket, resale_item, provider, monkeypatch):
    """Two runs take the same offer at once: the second skips the offer the
    first holds while it makes the refund. One refund, no failure."""
    if 'sqlite3' in django_settings.DATABASES['default']['ENGINE']:
        pytest.skip('the lock needs PostgreSQL (element42/test-postgres.sh)')
    with scopes_disabled():
        o = sold(event, ticket, resale_item, 'SELL1')
        due_now(o)
    holding = threading.Event()
    real = Order.propose_auto_refunds

    def slow_propose(self, amount, payments=None):
        # Inside the first transaction, holding the offer's lock.
        holding.set()
        time.sleep(HOLD)
        return real(self, amount, payments)

    monkeypatch.setattr(Order, 'propose_auto_refunds', slow_propose)
    assert race(holding) == []
    assert_refunded_once(o, provider)


@pytest.mark.django_db(transaction=True)
def test_race_run_during_the_provider_call_leaves_the_offer_alone(event, ticket, resale_item, provider,
                                                                  monkeypatch):
    """A second run arrives after the first committed `refunding` and while
    the provider runs, holding no lock: the offer is younger than the
    margin, so it is neither refunded again nor reported."""
    if 'sqlite3' in django_settings.DATABASES['default']['ENGINE']:
        pytest.skip('the lock needs PostgreSQL (element42/test-postgres.sh)')
    with scopes_disabled():
        o = sold(event, ticket, resale_item, 'SELL1')
        due_now(o)
    holding = threading.Event()

    def slow_refund(self, refund):
        provider.calls.append(refund.order.code)
        holding.set()
        time.sleep(HOLD)
        refund.done()

    monkeypatch.setattr(DummyPartialRefundablePaymentProvider, 'execute_refund', slow_refund)
    assert race(holding) == []
    assert_refunded_once(o, provider)


@pytest.mark.django_db(transaction=True)
def test_race_error_before_any_refund_is_reported_once(event, ticket, resale_item, provider, monkeypatch):
    """Two runs fail on the same offer before a refund is made: the first
    reports under the offer's lock, so the second, finding it held, neither
    takes the offer nor reports it again."""
    if 'sqlite3' in django_settings.DATABASES['default']['ENGINE']:
        pytest.skip('the lock needs PostgreSQL (element42/test-postgres.sh)')
    with scopes_disabled():
        o = sold(event, ticket, resale_item, 'SELL1')
        due_now(o)
    holding = threading.Event()

    def propose(self, amount, payments=None):
        raise RuntimeError('boom')

    real_report = refunds._report

    def slow_report(offer, reason, detail='', **extra):
        real_report(offer, reason, detail, **extra)
        if reason == 'error_retrying':
            # The report is made, not yet committed.
            holding.set()
            time.sleep(HOLD)

    monkeypatch.setattr(Order, 'propose_auto_refunds', propose)
    monkeypatch.setattr(refunds, '_report', slow_report)
    assert race(holding) == []
    with scopes_disabled():
        assert reload(o).state == ResaleOffer.STATE_SOLD
        assert failures(o).count() == 1


@pytest.mark.django_db
def test_a_refund_made_outside_pretix_stops_the_payout(event, ticket, resale_item, provider):
    """The provider reports the seller's payment charged back: paying the
    seller too would pay twice."""
    o = sold(event, ticket, resale_item, 'SELL1')
    other = sold(event, ticket, resale_item, 'SELL2')
    seller_order(o).payments.get().create_external_refund()
    assert seller_order(o).refunds.get().state == OrderRefund.REFUND_STATE_EXTERNAL
    refund_due(LATER())
    refund_due(LATER())
    assert provider.calls == ['SELL2']
    assert reload(o).state == ResaleOffer.STATE_REFUND_FAILED
    assert reload(other).state == ResaleOffer.STATE_REFUNDED
    entry = seller_order(o).all_logentries().get(action_type=REFUND_FAILED)
    assert entry.parsed_data['reason'] == 'external_refund'
    assert 'made outside pretix' in str(entry.display())
    assert entry.notification_type is not None
