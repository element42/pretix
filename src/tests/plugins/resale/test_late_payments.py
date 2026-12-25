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
"""Late payments on resale orders: the channel refuses them, and the
periodic run cancels and refunds what was paid."""
import json
import logging
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core import mail as djmail
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled
from tests.testdummy.payment import DummyFullRefundablePaymentProvider

from pretix.base.models import (
    Event, Order, OrderPayment, OrderPosition, OrderRefund, Organizer,
)
from pretix.base.models.items import Quota
from pretix.base.notifications import get_all_notification_types
from pretix.base.payment import PaymentException
from pretix.base.services.notifications import notify
from pretix.base.signals import periodic_task
from pretix.plugins.resale import signals as resale_signals
from pretix.plugins.resale.channels import ensure_channel
from pretix.plugins.resale.services import handover
from pretix.plugins.resale.services.handover import (
    reconcile, refund_late_payments,
)
from pretix.plugins.resale.settings import turn_on

PLUGIN = 'pretix.plugins.resale'
PROVIDER = 'testdummy_fullrefund'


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
def item(event):
    item = event.items.create(name='Beats only (resale)', default_price=Decimal('19.50'), admission=True,
                              all_sales_channels=False)
    item.limit_sales_channels.add(ensure_channel(event.organizer))
    event.quotas.create(name='Resale', size=5).items.add(item)
    event.settings.resale_map = json.dumps({str(item.pk): item.pk})
    return item


def reload(obj):
    return type(obj).objects.get(pk=obj.pk)


def expired_order(event, item, channel='resale', code='LATE1', status=Order.STATUS_EXPIRED):
    ensure_channel(event.organizer)
    order = Order.objects.create(
        code=code, event=event, email='buyer@example.org', status=status, datetime=now() - timedelta(days=3),
        expires=now() - timedelta(days=1), total=Decimal('19.50'), locale='en',
        sales_channel=event.organizer.sales_channels.get(identifier=channel),
    )
    OrderPosition.objects.create(order=order, item=item, price=Decimal('19.50'))
    order.payments.create(provider=PROVIDER, amount=order.total, state=OrderPayment.PAYMENT_STATE_CREATED)
    return order


def pay_late(order):
    try:
        order.payments.get(state=OrderPayment.PAYMENT_STATE_CREATED).confirm()
    except Quota.QuotaExceededException:
        pass
    return reload(order)


def logged(order, action):
    return order.all_logentries().filter(action_type=PLUGIN + '.' + action)


@pytest.mark.django_db
def test_late_payment_on_expired_resale_order_does_not_mark_it_paid(event, item):
    order = pay_late(expired_order(event, item))
    assert order.status == Order.STATUS_EXPIRED
    assert order.payments.get().state == OrderPayment.PAYMENT_STATE_CONFIRMED


@pytest.mark.django_db
def test_periodic_task_cancels_and_refunds_it(event, item):
    order = pay_late(expired_order(event, item))
    djmail.outbox = []
    periodic_task.send(sender=None)
    order = reload(order)
    assert order.status == Order.STATUS_CANCELED
    assert order.refunds.get().amount == Decimal('19.50')
    assert order.pending_sum == Decimal('0.00')
    assert logged(order, 'late_payment_refunded').count() == 1
    assert [m for m in djmail.outbox if 'no longer available' in m.subject and 'buyer@example.org' in m.to]
    # A second run does nothing more.
    djmail.outbox = []
    assert refund_late_payments(now()) == 0
    assert order.refunds.count() == 1
    assert logged(order, 'late_payment_refunded').count() == 1
    assert not djmail.outbox


@pytest.mark.django_db
def test_periodic_task_refunds_a_late_payment_with_the_plugin_unticked(event, item):
    order = pay_late(expired_order(event, item))
    event.plugins = 'tests.testdummy'
    event.save()
    periodic_task.send(sender=None)
    assert reload(order).status == Order.STATUS_CANCELED
    assert order.refunds.get().amount == Decimal('19.50')


@pytest.mark.django_db
def test_web_order_late_payment_unchanged(event, item):
    order = expired_order(event, item, channel='web')
    order.payments.update(state=OrderPayment.PAYMENT_STATE_CONFIRMED)
    assert refund_late_payments(now()) == 0
    order = reload(order)
    assert order.status == Order.STATUS_EXPIRED
    assert not order.refunds.exists()
    assert not logged(order, 'late_payment_refunded').exists()


@pytest.mark.django_db
def test_payment_on_a_cancelled_resale_order_is_refunded_once(event, item):
    order = expired_order(event, item, status=Order.STATUS_CANCELED)
    order.payments.update(state=OrderPayment.PAYMENT_STATE_CONFIRMED)
    assert refund_late_payments(now()) == 1
    assert refund_late_payments(now()) == 0
    order = reload(order)
    assert order.refunds.get().amount == Decimal('19.50')
    assert logged(order, 'late_payment_refunded').count() == 1


def gone_order(event, item, code='LATE1'):
    """A cancelled "gone" resale order, paid and not refunded: the process
    died before the refund."""
    order = expired_order(event, item, status=Order.STATUS_CANCELED, code=code)
    order.payments.update(state=OrderPayment.PAYMENT_STATE_CONFIRMED, payment_date=now() - timedelta(hours=1))
    order.log_action(PLUGIN + '.gone', data={'amount': '19.50'})
    return order


def after_the_margin():
    return now() + timedelta(minutes=11)


def requested(order):
    return order.all_logentries().filter(action_type='pretix.event.order.refund.requested')


def failing_provider(monkeypatch):
    def fail(self, refund):
        raise PaymentException('the provider is down')

    monkeypatch.setattr(DummyFullRefundablePaymentProvider, 'execute_refund', fail)


@pytest.mark.django_db
@pytest.mark.parametrize('late_first', [True, False])
def test_one_payment_is_refunded_once_across_the_late_run_and_the_retry(event, item, late_first):
    order = gone_order(event, item)
    for _i in range(2):
        if late_first:
            refund_late_payments(after_the_margin())
            reconcile(after_the_margin())
        else:
            reconcile(after_the_margin())
            refund_late_payments(after_the_margin())
    order = reload(order)
    assert order.refunds.count() == 1
    assert order.pending_sum == Decimal('0.00')


@pytest.mark.django_db
def test_a_gone_order_whose_refund_failed_is_not_refunded_again_late(event, item, monkeypatch):
    order = gone_order(event, item)
    with monkeypatch.context() as m:
        failing_provider(m)
        reconcile(after_the_margin())
    order = reload(order)
    assert order.refunds.get().state == OrderRefund.REFUND_STATE_FAILED
    assert requested(order).count() == 1
    djmail.outbox = []
    assert refund_late_payments(after_the_margin()) == 0
    assert reconcile(after_the_margin()) == 0
    assert order.refunds.count() == 1
    assert requested(order).count() == 1
    assert not logged(order, 'late_payment_refunded').exists()
    assert not djmail.outbox


@pytest.mark.django_db
def test_a_payment_after_the_gone_refund_is_refunded_late_and_alone_marked(event, item):
    order = gone_order(event, item)
    reconcile(after_the_margin())
    assert reload(order).refunds.count() == 1
    second = order.payments.create(
        provider=PROVIDER, amount=Decimal('19.50'), state=OrderPayment.PAYMENT_STATE_CONFIRMED,
        payment_date=now() + timedelta(minutes=1),
    )
    assert refund_late_payments(after_the_margin()) == 1
    order = reload(order)
    assert order.refunds.count() == 2
    assert order.pending_sum == Decimal('0.00')
    assert [e.parsed_data['payment'] for e in logged(order, 'late_payment_refunded')] == [second.local_id]
    assert refund_late_payments(after_the_margin()) == 0
    assert order.refunds.count() == 2


@pytest.mark.django_db
def test_a_cancelled_order_whose_refund_failed_is_not_retried_late(event, item, monkeypatch):
    """An organiser's cancel whose auto-refund failed belongs to the organiser."""
    order = expired_order(event, item, status=Order.STATUS_CANCELED)
    order.payments.update(state=OrderPayment.PAYMENT_STATE_CONFIRMED)
    failing_provider(monkeypatch)
    handover._refund(order.pk)
    order = reload(order)
    assert order.refunds.get().state == OrderRefund.REFUND_STATE_FAILED
    djmail.outbox = []
    assert refund_late_payments(now()) == 0
    assert order.refunds.count() == 1
    assert requested(order).count() == 1
    assert not logged(order, 'late_payment_refunded').exists()
    assert not djmail.outbox


@pytest.mark.django_db
def test_an_order_whose_only_payment_is_refunded_is_not_locked(event, item, monkeypatch):
    order = expired_order(event, item, status=Order.STATUS_CANCELED)
    order.payments.update(state=OrderPayment.PAYMENT_STATE_CONFIRMED)
    order.refunds.create(
        payment=order.payments.get(), provider=PROVIDER, amount=Decimal('5.00'),
        state=OrderRefund.REFUND_STATE_DONE, source=OrderRefund.REFUND_SOURCE_BUYER,
    )
    locked = []
    monkeypatch.setattr(handover, '_refund_late', lambda o: locked.append(o) or 0)
    assert refund_late_payments(now()) == 0
    assert locked == []


@pytest.mark.django_db
def test_a_gone_order_left_to_the_retry_is_not_refunded_late(event, item, monkeypatch):
    order = gone_order(event, item)
    order.log_action(PLUGIN + '.refund_retried', data={})
    calls = []
    monkeypatch.setattr(handover, '_try_auto_refund', lambda *a, **k: calls.append(a))
    refund_late_payments(after_the_margin())
    assert calls == []


@pytest.mark.django_db
def test_a_late_marked_gone_order_is_not_retried(event, item, monkeypatch):
    """The late run crashed past its marker: the retry leaves the order."""
    order = gone_order(event, item)
    order.log_action(PLUGIN + '.late_payment_refunded', data={'payment': 1, 'amount': '19.50'})
    calls = []
    monkeypatch.setattr(handover, '_try_auto_refund', lambda *a, **k: calls.append(a))
    reconcile(after_the_margin())
    assert calls == []


@pytest.mark.django_db
def test_periodic_receiver_logs_a_failing_late_run_and_still_reconciles(event, item, monkeypatch, caplog):
    ran = []

    def boom(now_dt):
        raise RuntimeError('boom')

    monkeypatch.setattr(handover, 'refund_late_payments', boom)
    monkeypatch.setattr(handover, 'reconcile', lambda now_dt: ran.append('reconcile'))
    with caplog.at_level(logging.ERROR):
        resale_signals.on_periodic_task(None)
    assert ran == ['reconcile']
    assert 'Resale step late payments failed' in caplog.text


@pytest.mark.django_db
def test_periodic_receiver_logs_a_failing_reconcile_and_still_refunds_late(event, item, monkeypatch, caplog):
    ran = []

    def boom(now_dt):
        raise RuntimeError('boom')

    monkeypatch.setattr(handover, 'reconcile', boom)
    monkeypatch.setattr(handover, 'refund_late_payments', lambda now_dt: ran.append('late'))
    with caplog.at_level(logging.ERROR):
        resale_signals.on_periodic_task(None)
    assert ran == ['late']
    assert 'Resale step reconcile failed' in caplog.text


@pytest.mark.django_db
def test_an_order_with_a_failed_refund_and_a_late_payment_is_left_to_the_organiser(event, item):
    order = expired_order(event, item, status=Order.STATUS_CANCELED)
    first = order.payments.get()
    first.state = OrderPayment.PAYMENT_STATE_CONFIRMED
    first.save()
    order.refunds.create(
        payment=first, provider=PROVIDER, amount=Decimal('19.50'), state=OrderRefund.REFUND_STATE_FAILED,
        source=OrderRefund.REFUND_SOURCE_BUYER,
    )
    order.payments.create(provider=PROVIDER, amount=Decimal('10.00'), state=OrderPayment.PAYMENT_STATE_CONFIRMED)
    djmail.outbox = []
    assert refund_late_payments(now()) == 0
    assert order.refunds.count() == 1
    assert not logged(order, 'late_payment_refunded').exists()
    assert not djmail.outbox
    assert logged(order, 'late_payment_left').count() == 1


@pytest.mark.django_db
def test_a_plain_late_payment_is_refunded_for_exactly_its_amount(event, item):
    order = expired_order(event, item, status=Order.STATUS_CANCELED)
    order.payments.update(state=OrderPayment.PAYMENT_STATE_CONFIRMED, amount=Decimal('12.34'))
    assert refund_late_payments(now()) == 1
    assert order.refunds.get().amount == Decimal('12.34')
    assert order.refunds.get().payment == order.payments.get()


@pytest.mark.django_db
def test_failed_late_refund_reaches_the_organiser(event, item):
    order = pay_late(expired_order(event, item))
    order.payments.update(provider='manual')
    assert refund_late_payments(now()) == 1
    order = reload(order)
    assert order.status == Order.STATUS_CANCELED
    assert requested(order).count() == 1
    assert logged(order, 'late_payment_refunded').count() == 1
    # The organiser has been told once: the next run does not try again.
    assert refund_late_payments(now()) == 0
    assert requested(order).count() == 1
    assert logged(order, 'late_payment_refunded').count() == 1


def late_payment(order, at=None, **kwargs):
    return order.payments.create(
        provider=PROVIDER, amount=Decimal('19.50'), state=OrderPayment.PAYMENT_STATE_CONFIRMED,
        payment_date=at, **kwargs,
    )


@pytest.mark.django_db
def test_a_half_created_gone_refund_is_left_alone(event, item):
    """Two payments before the "gone" entry, a refund row for one: the gone
    path is still at work."""
    order = gone_order(event, item)
    other = late_payment(order, now() - timedelta(hours=1))
    order.refunds.create(
        payment=order.payments.exclude(pk=other.pk).get(), provider=PROVIDER, amount=Decimal('19.50'),
        state=OrderRefund.REFUND_STATE_DONE, source=OrderRefund.REFUND_SOURCE_BUYER,
    )
    late_payment(order, now() + timedelta(minutes=1))
    assert refund_late_payments(after_the_margin()) == 0
    assert order.refunds.count() == 1
    assert not logged(order, 'late_payment_refunded').exists()
    assert not logged(order, 'late_payment_left').exists()


@pytest.mark.django_db
def test_a_gone_order_younger_than_the_margin_is_left_alone(event, item):
    order = gone_order(event, item)
    order.refunds.create(
        payment=order.payments.get(), provider=PROVIDER, amount=Decimal('19.50'),
        state=OrderRefund.REFUND_STATE_DONE, source=OrderRefund.REFUND_SOURCE_BUYER,
    )
    late_payment(order, now() + timedelta(minutes=1))
    assert refund_late_payments(now()) == 0
    assert not logged(order, 'late_payment_refunded').exists()
    assert refund_late_payments(after_the_margin()) == 1
    assert order.refunds.count() == 2


@pytest.mark.django_db
def test_a_payment_without_a_date_counts_by_its_creation(event, item):
    order = gone_order(event, item)
    reconcile(after_the_margin())
    later = late_payment(order)
    OrderPayment.objects.filter(pk=later.pk).update(created=now() + timedelta(minutes=1))
    assert refund_late_payments(after_the_margin()) == 1
    assert [e.parsed_data['payment'] for e in logged(reload(order), 'late_payment_refunded')] == [later.local_id]
    # A dateless payment created before the "gone" entry stays with the gone path.
    order2 = gone_order(event, item, code='LATE2')
    early = late_payment(order2)
    OrderPayment.objects.filter(pk=early.pk).update(created=now() - timedelta(hours=2))
    reconcile(after_the_margin())
    assert refund_late_payments(after_the_margin()) == 0
    assert not logged(reload(order2), 'late_payment_refunded').exists()


@pytest.mark.django_db
def test_two_runs_give_one_entry_and_one_notification_for_an_order_left_to_the_organiser(
        event, item, monkeypatch):
    order = expired_order(event, item, status=Order.STATUS_CANCELED)
    first = order.payments.get()
    first.state = OrderPayment.PAYMENT_STATE_CONFIRMED
    first.save()
    order.refunds.create(
        payment=first, provider=PROVIDER, amount=Decimal('19.50'), state=OrderRefund.REFUND_STATE_FAILED,
        source=OrderRefund.REFUND_SOURCE_BUYER,
    )
    late_payment(order, now())
    locked = []
    real = handover._refund_late
    monkeypatch.setattr(handover, '_refund_late', lambda *a: locked.append(a) or real(*a))
    sent = []
    monkeypatch.setattr(notify, 'apply_async', lambda *a, **k: sent.append(k.get('args', a[:1] and a[0])))
    assert refund_late_payments(now()) == 0
    assert refund_late_payments(now()) == 0
    entry = logged(order, 'late_payment_left').get()
    assert entry.action_type in get_all_notification_types(event)
    assert [entry.pk in ids for ids in sent] == [True]
    # The second run does not even lock the order.
    assert len(locked) == 1


@pytest.mark.django_db
def test_a_gone_order_whose_refund_was_only_requested_is_left_to_the_organiser(
        event, item, monkeypatch):
    order = gone_order(event, item)
    order.log_action('pretix.event.order.refund.requested')
    late_payment(order, now() + timedelta(minutes=1))
    djmail.outbox = []
    assert refund_late_payments(now()) == 0
    assert not logged(order, 'late_payment_left').exists()
    sent = []
    monkeypatch.setattr(notify, 'apply_async', lambda *a, **k: sent.append(k.get('args', a[:1] and a[0])))
    assert refund_late_payments(after_the_margin()) == 0
    assert refund_late_payments(after_the_margin()) == 0
    entry = logged(order, 'late_payment_left').get()
    assert [entry.pk in ids for ids in sent] == [True]
    assert order.refunds.count() == 0
    assert not logged(order, 'late_payment_refunded').exists()
    assert not djmail.outbox


@pytest.mark.django_db
def test_orders_with_nothing_late_are_not_locked(event, item, monkeypatch):
    """A payment that carries the marker, and a payment before the "gone" entry."""
    marked = expired_order(event, item, status=Order.STATUS_CANCELED)
    marked.payments.update(state=OrderPayment.PAYMENT_STATE_CONFIRMED, provider='manual')
    assert refund_late_payments(now()) == 1
    gone_order(event, item, code='LATE2')
    locked = []
    monkeypatch.setattr(handover, '_refund_late', lambda *a: locked.append(a) or 0)
    assert refund_late_payments(after_the_margin()) == 0
    assert locked == []
