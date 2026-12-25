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
"""The hand-over: a paid resale order takes over the oldest offer of its
resale product, the seller's ticket is blocked and zeroed with the resale
charge as a fee, and a buyer whose ticket is gone is cancelled and refunded."""
import json
import threading
import time
from datetime import timedelta
from decimal import Decimal

import pytest
from django.conf import settings as django_settings
from django.core import mail as djmail
from django.db import connection, transaction
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from pretix.base.models import (
    Event, Order, OrderPayment, OrderPosition, OrderRefund, Organizer,
)
from pretix.base.notifications import get_all_notification_types
from pretix.base.services.checkin import CheckInError, perform_checkin
from pretix.base.services.locking import LockTimeoutException
from pretix.base.services.orders import (
    OrderChangeManager, OrderError, cancel_order, mark_order_expired,
    reactivate_order,
)
from pretix.base.signals import periodic_task
from pretix.plugins.resale import signals as resale_signals
from pretix.plugins.resale.channels import ensure_channel
from pretix.plugins.resale.models import (
    ResaleAlert, ResaleAlertNotice, ResaleOffer,
)
from pretix.plugins.resale.services import handover, offers
from pretix.plugins.resale.services.handover import hand_over, reconcile
from pretix.plugins.resale.services.offers import BLOCK_SOLD, offer
from pretix.plugins.resale.settings import MAIL_SOLD, turn_on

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
def ticket(event):
    return event.items.create(name='Beats only', default_price=Decimal('19.50'), admission=True)


@pytest.fixture
def resale_item(event, ticket):
    item = event.items.create(name='Beats only (resale)', default_price=Decimal('19.50'), admission=True,
                              all_sales_channels=False)
    item.limit_sales_channels.add(ensure_channel(event.organizer))
    event.quotas.create(name='Resale', size=0).items.add(item)
    event.settings.resale_map = json.dumps({str(ticket.pk): item.pk})
    return item


def resale_quota(item):
    return item.quotas.get()


def reload(obj):
    return type(obj).objects.get(pk=obj.pk)


def make_order(event, items, code, status=Order.STATUS_PAID, email='seller@example.org', channel='web'):
    """An order of the given (item, price) pairs."""
    order = Order.objects.create(
        code=code, event=event, email=email, status=status, datetime=now(),
        expires=now() + timedelta(days=1), total=sum(p for _i, p in items), locale='en',
        sales_channel=event.organizer.sales_channels.get(identifier=channel),
    )
    for item, price in items:
        OrderPosition.objects.create(order=order, item=item, price=price)
    return order


def seller_ticket(event, ticket, code='SELL1', extra=()):
    """A paid seller's ticket, offered for resale."""
    order = make_order(event, [(ticket, Decimal('19.50'))] + list(extra), code)
    position = order.positions.get(item=ticket)
    return offer(position)


def buyer_order(event, resale_item, code='BUY1', count=1, email='buyer@example.org'):
    """A resale order awaiting its payment."""
    ensure_channel(event.organizer)
    order = make_order(event, [(resale_item, Decimal('19.50'))] * count, code, status=Order.STATUS_PENDING,
                       email=email, channel='resale')
    order.payments.create(provider=PROVIDER, amount=order.total, state=OrderPayment.PAYMENT_STATE_CREATED)
    return order


def pay(order):
    order.payments.get(state=OrderPayment.PAYMENT_STATE_CREATED).confirm()
    return reload(order)


def seller_position(o):
    return OrderPosition.all.get(pk=o.position_id)


def logged(order, action):
    return order.all_logentries().filter(action_type=PLUGIN + '.' + action)


@pytest.mark.django_db
def test_paid_resale_order_blocks_and_zeroes_the_oldest_offer(event, ticket, resale_item):
    oldest = seller_ticket(event, ticket, 'SELL1')
    newer = seller_ticket(event, ticket, 'SELL2')
    buyer = pay(buyer_order(event, resale_item))
    assert buyer.status == Order.STATUS_PAID

    oldest = reload(oldest)
    assert oldest.state == ResaleOffer.STATE_SOLD
    assert oldest.buyer_position == buyer.positions.get()
    assert oldest.sold_at is not None
    assert oldest.refund_due == oldest.sold_at + timedelta(days=7)
    sold = seller_position(oldest)
    assert sold.blocked == [BLOCK_SOLD]
    assert sold.price == Decimal('0.00')
    assert reload(newer).state == ResaleOffer.STATE_OFFERED
    assert logged(sold.order, 'sold').count() == 1
    assert logged(buyer, 'bought').count() == 1
    # One offer left, plus the place the buyer holds.
    assert resale_quota(resale_item).size == 2


@pytest.mark.django_db
def test_seller_order_gets_the_charge_fee_and_new_total(event, ticket, resale_item):
    rule = event.tax_rules.create(name='Service', rate=Decimal('9.00'))
    event.settings.resale_charge_tax_rule = rule.pk
    other = event.items.create(name='Locker', default_price=Decimal('5.00'), admission=False)
    o = seller_ticket(event, ticket, extra=[(other, Decimal('5.00'))])
    pay(buyer_order(event, resale_item))
    order = reload(seller_position(o).order)
    assert order.total == Decimal('7.00')
    fee = order.fees.get()
    assert fee.fee_type == fee.FEE_TYPE_OTHER
    assert fee.internal_type == 'resale'
    assert fee.description == 'Resale charge'
    assert fee.value == Decimal('2.00')
    assert fee.tax_rule == rule
    assert fee.tax_rate == Decimal('9.00')
    assert order.status == Order.STATUS_PAID


@pytest.mark.django_db
def test_fee_line_reads_in_the_sellers_language(event, ticket, resale_item):
    o = seller_ticket(event, ticket)
    Order.objects.filter(pk=seller_position(o).order_id).update(locale='nl')
    pay(buyer_order(event, resale_item))
    assert seller_position(o).order.fees.get().description == 'Doorverkoopkosten'


@pytest.mark.django_db
def test_fee_comes_from_the_stored_offer(event, ticket, resale_item):
    o = seller_ticket(event, ticket)
    event.settings.resale_charge = Decimal('3.00')
    pay(buyer_order(event, resale_item))
    order = reload(seller_position(o).order)
    assert order.fees.get().value == Decimal('2.00')
    assert order.total == Decimal('2.00')


@pytest.mark.django_db
def test_seller_gets_exactly_one_email(event, ticket, resale_item):
    o = seller_ticket(event, ticket)
    djmail.outbox = []
    pay(buyer_order(event, resale_item))
    to_seller = [m for m in djmail.outbox if m.to == ['seller@example.org']]
    assert len(to_seller) == 1
    message = to_seller[0]
    assert 'has been resold' in message.subject
    assert '{' not in message.subject and '{' not in message.body
    assert '17.50' in message.body
    assert reload(o).refund_due.astimezone(event.timezone).strftime('%Y') in message.body


@pytest.mark.django_db
def test_buyer_gets_their_ticket_email_as_any_order(event, ticket, resale_item):
    seller_ticket(event, ticket)
    djmail.outbox = []
    buyer = pay(buyer_order(event, resale_item))
    to_buyer = [m for m in djmail.outbox if m.to == ['buyer@example.org']]
    assert [m.subject for m in to_buyer] == ['Payment received for your order: {}'.format(buyer.code)]


@pytest.mark.django_db
def test_order_paid_twice_hands_over_once(event, ticket, resale_item):
    first = seller_ticket(event, ticket, 'SELL1')
    second = seller_ticket(event, ticket, 'SELL2')
    buyer = pay(buyer_order(event, resale_item))
    cancel_order(buyer.pk, send_mail=False)
    reactivate_order(reload(buyer), force=True)
    assert reload(buyer).status == Order.STATUS_PAID
    hand_over(reload(buyer))
    assert reload(first).state == ResaleOffer.STATE_SOLD
    assert reload(second).state == ResaleOffer.STATE_OFFERED
    assert logged(buyer, 'bought').count() == 1
    assert seller_position(first).order.fees.count() == 1


@pytest.mark.django_db
def test_checked_in_offer_is_not_handed_over(event, ticket, resale_item, django_capture_on_commit_callbacks):
    oldest = seller_ticket(event, ticket, 'SELL1')
    newer = seller_ticket(event, ticket, 'SELL2')
    clist = event.checkin_lists.create(name='Door', all_products=True)
    # A check-in whose withdraw has not happened (yet).
    seller_position(oldest).checkins.create(list=clist)
    with django_capture_on_commit_callbacks(execute=True):
        pay(buyer_order(event, resale_item))
    assert reload(oldest).state == ResaleOffer.STATE_WITHDRAWN
    assert not seller_position(oldest).blocked
    assert reload(newer).state == ResaleOffer.STATE_SOLD


@pytest.mark.django_db
def test_buyers_own_ticket_is_not_handed_over_to_them(event, ticket, resale_item):
    """A resale order holding an offered ticket of its own (bought through
    resale before) does not take its own offer."""
    seller_ticket(event, ticket, 'SELL1')
    buyer = pay(buyer_order(event, resale_item, 'BUY1'))
    own = offer(buyer.positions.get())
    other = seller_ticket(event, ticket, 'SELL2')
    # A second position in the same order, paid later.
    pos = OrderPosition.objects.create(order=buyer, item=resale_item, price=Decimal('19.50'))
    hand_over(reload(buyer))
    assert reload(own).state == ResaleOffer.STATE_OFFERED
    assert reload(other).buyer_position == pos


@pytest.mark.django_db
def test_no_offer_left_cancels_and_refunds_the_buyer(event, resale_item, django_capture_on_commit_callbacks):
    order = buyer_order(event, resale_item)
    djmail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        pay(order)
    order = reload(order)
    assert order.status == Order.STATUS_CANCELED
    refund = order.refunds.get()
    assert refund.amount == Decimal('19.50')
    assert refund.state == OrderRefund.REFUND_STATE_DONE
    gone = [m for m in djmail.outbox if 'no longer available' in m.subject]
    assert len(gone) == 1
    assert gone[0].to == ['buyer@example.org']
    assert '19.50' in gone[0].body and order.code in gone[0].body
    assert '{' not in gone[0].subject and '{' not in gone[0].body
    assert logged(order, 'gone').count() == 1
    assert not order.all_logentries().filter(action_type='pretix.event.order.refund.requested').exists()


@pytest.mark.django_db
def test_gone_cancels_the_whole_order_and_keeps_the_buyers_alert(event, ticket, resale_item,
                                                                 django_capture_on_commit_callbacks):
    only = seller_ticket(event, ticket)
    alert = ResaleAlert.objects.create(event=event, email='buyer@example.org', locale='en')
    alert.items.add(resale_item)
    order = buyer_order(event, resale_item, count=2)
    with django_capture_on_commit_callbacks(execute=True):
        pay(order)
    order = reload(order)
    assert order.status == Order.STATUS_CANCELED
    # The savepoint rolled back: the one offer is still offered, the seller's ticket untouched.
    assert reload(only).state == ResaleOffer.STATE_OFFERED
    assert not seller_position(only).blocked
    assert not logged(seller_position(only).order, 'sold').exists()
    assert order.refunds.get().amount == Decimal('39.00')
    assert list(reload(alert).items.all()) == [resale_item]


@pytest.mark.django_db
def test_gone_without_an_automatic_refund_asks_the_organiser(event, resale_item, django_capture_on_commit_callbacks):
    order = buyer_order(event, resale_item)
    order.payments.update(provider='manual')
    with django_capture_on_commit_callbacks(execute=True):
        pay(order)
    order = reload(order)
    assert order.status == Order.STATUS_CANCELED
    assert order.all_logentries().filter(action_type='pretix.event.order.refund.requested').exists()
    assert logged(order, 'gone').count() == 1


@pytest.mark.django_db
def test_buying_removes_that_product_from_the_buyers_alert(event, ticket, resale_item,
                                                           django_capture_on_commit_callbacks):
    other_resale = event.items.create(name='Weekend (resale)', default_price=Decimal('39.00'), admission=True)
    alert = ResaleAlert.objects.create(event=event, email=' Buyer@Example.org ', locale='en')
    alert.items.add(resale_item, other_resale)
    seller_ticket(event, ticket)
    with django_capture_on_commit_callbacks(execute=True):
        pay(buyer_order(event, resale_item, email='BUYER@example.org '))
    assert list(reload(alert).items.all()) == [other_resale]


@pytest.mark.django_db
def test_alert_without_products_left_is_deleted(event, ticket, resale_item, django_capture_on_commit_callbacks):
    alert = ResaleAlert.objects.create(event=event, email='buyer@example.org', locale='en')
    alert.items.add(resale_item)
    kept = ResaleAlert.objects.create(event=event, email='other@example.org', locale='en')
    kept.items.add(resale_item)
    seller_ticket(event, ticket)
    with django_capture_on_commit_callbacks(execute=True):
        pay(buyer_order(event, resale_item))
    assert not ResaleAlert.objects.filter(pk=alert.pk).exists()
    assert list(reload(kept).items.all()) == [resale_item]


@pytest.mark.django_db
def test_blocked_ticket_is_refused_at_checkin(event, ticket, resale_item):
    o = seller_ticket(event, ticket)
    buyer = pay(buyer_order(event, resale_item))
    clist = event.checkin_lists.create(name='Door', all_products=True)
    with pytest.raises(CheckInError) as e:
        perform_checkin(seller_position(o), clist, {})
    assert e.value.code == 'blocked'
    perform_checkin(buyer.positions.get(), clist, {})
    assert buyer.positions.get().checkins.count() == 1


@pytest.mark.django_db
def test_quota_counts_sold_offers_until_buyer_cancelled(event, ticket, resale_item):
    seller_ticket(event, ticket)
    assert resale_quota(resale_item).size == 1
    buyer = pay(buyer_order(event, resale_item))
    assert resale_quota(resale_item).size == 1
    assert resale_quota(resale_item).availability(count_waitinglist=False)[1] == 0
    cancel_order(buyer.pk, send_mail=False)
    assert resale_quota(resale_item).size == 0


@pytest.mark.django_db
def test_sold_ticket_row_is_red_on_the_sellers_order_page(client, event, ticket, resale_item):
    from bs4 import BeautifulSoup

    o = seller_ticket(event, ticket)
    pay(buyer_order(event, resale_item))
    order = seller_position(o).order
    content = client.get('/dummy/dummy/order/{}/{}/'.format(order.code, order.secret)).content.decode()
    rows = [r for r in BeautifulSoup(content, 'lxml').select('main .rows .row') if 'Beats only' in r.get_text()]
    assert len(rows) == 1
    assert 'row-danger' in rows[0]['class']
    assert 'Resold' in rows[0].get_text()
    assert not rows[0].select('.downloads a.btn-chip')


@pytest.mark.django_db
def test_expired_unpaid_resale_order_frees_the_offer(event, ticket, resale_item):
    o = seller_ticket(event, ticket)
    order = buyer_order(event, resale_item)
    assert resale_quota(resale_item).availability(count_waitinglist=False)[1] == 0
    mark_order_expired(order)
    assert reload(o).state == ResaleOffer.STATE_OFFERED
    # The ticket is back on the resale page: its place is free again.
    assert resale_quota(resale_item).availability(count_waitinglist=False)[1] == 1


# Failures never reach the payment


@pytest.mark.django_db
def test_exception_is_logged_and_not_raised_into_payment(event, ticket, resale_item, monkeypatch):
    o = seller_ticket(event, ticket)

    def fail(self, *args, **kwargs):
        raise RuntimeError('boom')

    monkeypatch.setattr(OrderChangeManager, 'commit', fail)
    buyer = pay(buyer_order(event, resale_item))
    assert buyer.status == Order.STATUS_PAID
    assert reload(o).state == ResaleOffer.STATE_OFFERED
    assert not seller_position(o).blocked
    entry = logged(buyer, 'handover_failed').get()
    assert 'boom' in entry.parsed_data['error']
    assert entry.notification_type is not None
    assert not logged(buyer, 'bought').exists()


@pytest.mark.django_db
def test_lock_timeout_leaves_confirm_returning_with_the_order_paid(event, ticket, resale_item, monkeypatch):
    o = seller_ticket(event, ticket)

    def timeout(*args, **kwargs):
        raise LockTimeoutException()

    monkeypatch.setattr(offers, 'lock_objects', timeout)
    buyer = pay(buyer_order(event, resale_item))
    assert buyer.status == Order.STATUS_PAID
    assert reload(o).state == ResaleOffer.STATE_OFFERED
    assert logged(buyer, 'handover_failed').count() == 1


@pytest.mark.django_db
def test_failed_hand_over_is_completed_by_the_next_periodic_run(event, ticket, resale_item, monkeypatch):
    o = seller_ticket(event, ticket)
    real = OrderChangeManager.commit

    def fail(self, *args, **kwargs):
        raise RuntimeError('boom')

    monkeypatch.setattr(OrderChangeManager, 'commit', fail)
    buyer = pay(buyer_order(event, resale_item))
    assert reload(o).state == ResaleOffer.STATE_OFFERED
    monkeypatch.setattr(OrderChangeManager, 'commit', real)

    periodic_task.send(sender=None)
    o = reload(o)
    assert o.state == ResaleOffer.STATE_SOLD
    assert o.buyer_position == buyer.positions.get()
    # Nothing left to retry.
    assert reconcile(now()) == 0
    assert logged(buyer, 'bought').count() == 1


@pytest.mark.django_db
def test_periodic_run_cancels_a_gone_order_left_paid(event, resale_item, monkeypatch,
                                                     django_capture_on_commit_callbacks):
    """A process that died before the "gone" cancel: the next run cancels."""
    monkeypatch.setattr(handover, 'hand_over', lambda order: None)
    order = pay(buyer_order(event, resale_item))
    assert order.status == Order.STATUS_PAID
    monkeypatch.undo()
    with django_capture_on_commit_callbacks(execute=True):
        assert reconcile(now()) == 1
    assert reload(order).status == Order.STATUS_CANCELED
    assert logged(order, 'gone').count() == 1


# One lock call, and the hand-over's own change


def count_lock_calls(monkeypatch):
    """Spies on every `lock_objects` the hand-over can reach."""
    from pretix.base.services import locking, orders as order_services

    calls = []
    real = locking.lock_objects

    def spy(objects, *args, **kwargs):
        calls.append(list(objects))
        return real(objects, *args, **kwargs)

    for module in (offers, order_services, locking):
        monkeypatch.setattr(module, 'lock_objects', spy)
    return calls


@pytest.mark.django_db
def test_hand_over_takes_one_lock(event, ticket, resale_item, monkeypatch):
    o = seller_ticket(event, ticket)
    order = buyer_order(event, resale_item)
    order.status = Order.STATUS_PAID
    order.save()
    calls = count_lock_calls(monkeypatch)
    hand_over(reload(order))
    assert reload(o).state == ResaleOffer.STATE_SOLD
    assert len(calls) == 1
    assert [q.pk for q in calls[0]] == [resale_quota(resale_item).pk]


@pytest.mark.django_db
def test_order_changed_skips_the_hand_overs_own_change(event, ticket, resale_item, monkeypatch):
    """The seller's ticket is itself a resale product (bought through resale
    and offered again): the hand-over's change of the seller's order fires
    order_changed, whose receiver leaves the just-sold offer alone."""
    seller_ticket(event, ticket, 'SELL1')
    first_buyer = pay(buyer_order(event, resale_item, 'BUY1', email='first@example.org'))
    again = offer(first_buyer.positions.get())
    seen = []
    real = resale_signals._withdraw_and_sync

    def spy(event, to_withdraw, to_sync):
        seen.append((list(to_withdraw), list(to_sync)))
        return real(event, to_withdraw, to_sync)

    monkeypatch.setattr(resale_signals, '_withdraw_and_sync', spy)
    order = buyer_order(event, resale_item, 'BUY2')
    order.status = Order.STATUS_PAID
    order.save()
    calls = count_lock_calls(monkeypatch)
    hand_over(reload(order))
    again = reload(again)
    assert again.state == ResaleOffer.STATE_SOLD
    assert again.buyer_position == order.positions.get()
    assert seen == []
    assert len(calls) == 1
    assert not logged(first_buyer, 'failed').exists()
    # Another change of that order still reaches the receiver.
    ocm = OrderChangeManager(reload(first_buyer), notify=False)
    ocm.change_price(OrderPosition.objects.get(pk=again.position_id), Decimal('0.00'))
    ocm.commit()
    assert len(seen) == 1


@pytest.mark.django_db
def test_hand_over_of_an_order_without_resale_tickets_does_nothing(event, ticket, resale_item, monkeypatch):
    seller_ticket(event, ticket)
    order = make_order(event, [(ticket, Decimal('19.50'))], 'WEB1')
    calls = count_lock_calls(monkeypatch)
    hand_over(order)
    assert calls == []
    assert not order.all_logentries().filter(action_type__startswith=PLUGIN).exists()


# Concurrency, on PostgreSQL

HOLD = 1.5


def needs_postgres():
    if 'sqlite3' in django_settings.DATABASES['default']['ENGINE']:
        pytest.skip('the lock needs PostgreSQL (element42/test-postgres.sh)')


def run_threads(*targets):
    errors = []

    def run(fn):
        try:
            with scopes_disabled():
                fn()
        except Exception as e:
            errors.append(e)
        finally:
            connection.close()

    threads = []
    for fn, wait_for in targets:
        if wait_for is not None:
            assert wait_for.wait(30), 'the first thread never reached its hold'
        t = threading.Thread(target=run, args=(fn,))
        t.start()
        threads.append(t)
    for t in threads:
        t.join(30)
    assert not any(t.is_alive() for t in threads)
    return errors


@pytest.mark.django_db(transaction=True)
def test_race_two_paid_orders_for_one_offer_hand_over_once(event, ticket, resale_item, monkeypatch):
    """Two buyers pay for the last offer at once: the second waits on the
    quota's lock until the first commits, finds no offer, and is cancelled
    and refunded. Never two valid tickets."""
    needs_postgres()
    o = seller_ticket(event, ticket)
    first = buyer_order(event, resale_item, 'BUY1', email='first@example.org')
    second = buyer_order(event, resale_item, 'BUY2', email='second@example.org')

    holding = threading.Event()
    real_send = offers._send

    def slow_send(offer_, mail_texts):
        real_send(offer_, mail_texts)
        if mail_texts is MAIL_SOLD:
            # The first hand-over is inside its transaction, holding the lock.
            holding.set()
            time.sleep(HOLD)

    monkeypatch.setattr(offers, '_send', slow_send)
    errors = run_threads(
        (lambda: pay(Order.objects.get(pk=first.pk)), None),
        (lambda: pay(Order.objects.get(pk=second.pk)), holding),
    )
    assert errors == []
    with scopes_disabled():
        o = ResaleOffer.objects.get(pk=o.pk)
        assert o.state == ResaleOffer.STATE_SOLD
        assert o.buyer_position.order_id == first.pk
        assert Order.objects.get(pk=first.pk).status == Order.STATUS_PAID
        second = Order.objects.get(pk=second.pk)
        assert second.status == Order.STATUS_CANCELED
        assert second.refunds.get().amount == Decimal('19.50')
        assert logged(second, 'gone').count() == 1
        assert ResaleOffer.objects.filter(state=ResaleOffer.STATE_SOLD).count() == 1
        assert resale_quota(resale_item).size == 1


@pytest.mark.django_db(transaction=True)
def test_race_checkin_during_hand_over_leaves_one_valid_ticket(event, ticket, resale_item, monkeypatch):
    """The seller's ticket is scanned while a buyer pays: the scan holds the
    ticket's row, so the hand-over skips it rather than wait, and leaves the
    paid order to the periodic run, which finds the offer withdrawn and
    cancels the buyer. The seller's ticket is the one valid one."""
    needs_postgres()
    o = seller_ticket(event, ticket)
    buyer = buyer_order(event, resale_item)
    clist = event.checkin_lists.create(name='Door', all_products=True)

    holding = threading.Event()
    real = resale_signals._withdraw_and_sync

    def slow(event_, to_withdraw, to_sync):
        if to_withdraw:
            # The check-in holds the ticket's row, before its withdraw.
            holding.set()
            time.sleep(HOLD)
        return real(event_, to_withdraw, to_sync)

    monkeypatch.setattr(resale_signals, '_withdraw_and_sync', slow)
    done = {}

    def pay_buyer():
        start = time.monotonic()
        pay(Order.objects.get(pk=buyer.pk))
        done['pay'] = time.monotonic() - start

    errors = run_threads(
        (lambda: perform_checkin(OrderPosition.objects.get(pk=o.position_id), clist, {}), None),
        (pay_buyer, holding),
    )
    assert errors == []
    # The payment did not wait for the scan.
    assert done['pay'] < HOLD
    with scopes_disabled():
        seller = OrderPosition.all.get(pk=o.position_id)
        assert seller.checkins.count() == 1
        assert not seller.blocked
        assert ResaleOffer.objects.get(pk=o.pk).state == ResaleOffer.STATE_WITHDRAWN
        assert Order.objects.get(pk=buyer.pk).status == Order.STATUS_PAID
        assert reconcile(now()) == 1
        assert Order.objects.get(pk=buyer.pk).status == Order.STATUS_CANCELED
        # Really gone: nothing is left to retry.
        assert reconcile(now()) == 0
        assert resale_quota(resale_item).size == 0


@pytest.mark.django_db(transaction=True)
def test_race_a_momentarily_locked_ticket_is_sold_by_the_next_run(event, ticket, resale_item):
    """Another change holds the seller's ticket's row while a buyer pays (no
    check-in: the ticket stays free). The buyer is not told it is gone: the
    order stays paid, nothing is reported, and the next run sells the ticket."""
    needs_postgres()
    o = seller_ticket(event, ticket)
    buyer = buyer_order(event, resale_item)
    holding, paid = threading.Event(), threading.Event()

    def hold():
        with transaction.atomic():
            OrderPosition.all.select_for_update(of=('self',)).get(pk=o.position_id)
            holding.set()
            assert paid.wait(20)

    def pay_buyer():
        try:
            pay(Order.objects.get(pk=buyer.pk))
        finally:
            paid.set()

    assert run_threads((hold, None), (pay_buyer, holding)) == []
    with scopes_disabled():
        buyer = Order.objects.get(pk=buyer.pk)
        assert buyer.status == Order.STATUS_PAID
        assert not buyer.refunds.exists()
        assert not logged(buyer, 'handover_failed').exists()
        assert ResaleOffer.objects.get(pk=o.pk).state == ResaleOffer.STATE_OFFERED
        assert reconcile(now()) == 1
        assert ResaleOffer.objects.get(pk=o.pk).buyer_position.order_id == buyer.pk
        assert reconcile(now()) == 0


@pytest.mark.django_db(transaction=True)
def test_race_two_offers_of_one_ticket_mail_the_alerts_once(event, ticket, resale_item, monkeypatch):
    """Two workers take the ticket's two queued mailings at once."""
    needs_postgres()
    o = seller_ticket(event, ticket)
    order_pk = seller_position(o).order_id
    ResaleAlert.objects.create(event=event, email='a@example.org', locale='en').items.add(resale_item)
    djmail.outbox = []
    holding = threading.Event()
    real = offers.send_alert_mail

    def slow(*args, **kwargs):
        holding.set()
        time.sleep(HOLD)
        return real(*args, **kwargs)

    monkeypatch.setattr(offers, 'send_alert_mail', slow)

    def notify():
        offers.notify_alerts.apply(args=(event.pk, resale_item.pk, order_pk, o.position_id), throw=True)

    assert run_threads((notify, None), (notify, holding)) == []
    assert len([m for m in djmail.outbox if m.to == ['a@example.org']]) == 1


# The seller's order, locked

@pytest.mark.django_db
@pytest.mark.parametrize('other_offer', [False, True])
def test_seller_order_cancelled_during_the_hand_over_is_not_sold(event, ticket, resale_item, monkeypatch,
                                                                 django_capture_on_commit_callbacks, other_offer):
    """pretix's cancel commits the seller's order before its receiver waits
    on the resale quota the hand-over holds. A cancel that commits after the
    ticket was locked is read on the seller's locked order row, and the offer
    is passed over."""
    o = seller_ticket(event, ticket, 'SELL1')
    newer = seller_ticket(event, ticket, 'SELL2') if other_offer else None
    real = handover._lock_ticket

    def cancel_meanwhile(pk):
        seller = real(pk)
        if pk == o.position_id:
            Order.objects.filter(pk=seller.order_id).update(status=Order.STATUS_CANCELED)
        return seller

    monkeypatch.setattr(handover, '_lock_ticket', cancel_meanwhile)
    order = buyer_order(event, resale_item)
    with django_capture_on_commit_callbacks(execute=True):
        pay(order)
    # Without another offer the rollback undoes this test's cancel too, so
    # the offer can be sold again.
    assert reload(o).state == (ResaleOffer.STATE_WITHDRAWN if other_offer else ResaleOffer.STATE_OFFERED)
    assert not seller_position(o).blocked
    assert not seller_position(o).order.fees.exists()
    order = reload(order)
    if other_offer:
        assert order.status == Order.STATUS_PAID
        assert reload(newer).buyer_position == order.positions.get()
    else:
        assert order.status == Order.STATUS_CANCELED
        assert logged(order, 'gone').count() == 1


UNSELLABLE = ['not_paid', 'cancelled', 'blocked', 'checked_in', 'price_changed', 'product_changed']


def make_unsellable(o, condition):
    """Through update(), past the receivers that would withdraw the offer."""
    pos = seller_position(o)
    if condition == 'not_paid':
        Order.objects.filter(pk=pos.order_id).update(status=Order.STATUS_PENDING)
    elif condition == 'cancelled':
        OrderPosition.all.filter(pk=pos.pk).update(canceled=True)
    elif condition == 'blocked':
        OrderPosition.all.filter(pk=pos.pk).update(blocked=['admin'])
    elif condition == 'checked_in':
        pos.checkins.create(list=o.event.checkin_lists.create(name='Door', all_products=True))
    elif condition == 'product_changed':
        other = o.event.items.create(name='Bites & Beats', default_price=Decimal('19.50'), admission=True)
        OrderPosition.all.filter(pk=pos.pk).update(item=other)
    else:
        OrderPosition.all.filter(pk=pos.pk).update(price=Decimal('10.00'))


@pytest.mark.django_db
@pytest.mark.parametrize('condition', UNSELLABLE)
def test_unsellable_oldest_offer_is_passed_over(event, ticket, resale_item, condition,
                                                django_capture_on_commit_callbacks):
    oldest = seller_ticket(event, ticket, 'SELL1')
    newer = seller_ticket(event, ticket, 'SELL2')
    make_unsellable(oldest, condition)
    with django_capture_on_commit_callbacks(execute=True):
        pay(buyer_order(event, resale_item))
    assert reload(oldest).state == ResaleOffer.STATE_WITHDRAWN
    assert reload(newer).state == ResaleOffer.STATE_SOLD


@pytest.mark.django_db
@pytest.mark.parametrize('condition', UNSELLABLE)
def test_unsellable_last_offer_is_withdrawn_though_the_hand_over_rolls_back(
        event, ticket, resale_item, condition, django_capture_on_commit_callbacks):
    """Only one buyer is charged for a ticket that cannot be sold: the "gone"
    rollback leaves the offer's withdrawal standing."""
    o = seller_ticket(event, ticket)
    make_unsellable(o, condition)
    order = buyer_order(event, resale_item)
    djmail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        pay(order)
    assert reload(order).status == Order.STATUS_CANCELED
    assert reload(o).state == ResaleOffer.STATE_WITHDRAWN
    assert resale_quota(resale_item).size == 0
    entry = logged(seller_position(o).order, 'withdrawn').get()
    assert entry.parsed_data['reason'] == condition
    assert entry.parsed_data['forced'] is True
    # The seller hears of it while the ticket stays theirs to use.
    told = [m for m in djmail.outbox if m.to == ['seller@example.org']]
    assert len(told) == (1 if condition in ('not_paid', 'price_changed', 'product_changed') else 0)


@pytest.mark.django_db
@pytest.mark.parametrize('condition', UNSELLABLE)
def test_periodic_run_withdraws_an_offer_that_cannot_be_sold(event, ticket, resale_item, condition):
    o = seller_ticket(event, ticket, 'SELL1')
    kept = seller_ticket(event, ticket, 'SELL2')
    make_unsellable(o, condition)
    periodic_task.send(sender=None)
    periodic_task.send(sender=None)
    assert reload(o).state == ResaleOffer.STATE_WITHDRAWN
    assert reload(kept).state == ResaleOffer.STATE_OFFERED
    assert resale_quota(resale_item).size == 1
    assert logged(seller_position(o).order, 'withdrawn').count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize('change', ['change_item', 'add_position'])
def test_sale_change_refuses_to_grow_a_quota(event, ticket, resale_item, monkeypatch, change):
    weekend = event.items.create(name='Weekend', default_price=Decimal('39.00'), admission=True)
    event.quotas.create(name='Weekend', size=10).items.add(weekend)
    order = make_order(event, [(ticket, Decimal('19.50'))], 'SELL1')
    calls = count_lock_calls(monkeypatch)
    ocm = handover._SaleChange(order, notify=False)
    if change == 'change_item':
        ocm.change_item(order.positions.get(), weekend, None)
    else:
        ocm.add_position(weekend, None, Decimal('39.00'))
    with pytest.raises(OrderError):
        ocm.commit()
    assert calls == []
    assert [p.item for p in reload(order).positions.all()] == [ticket]


@pytest.mark.django_db
def test_sale_change_refuses_to_take_a_seat(event, ticket):
    order = make_order(event, [(ticket, Decimal('19.50'))], 'SELL1')
    ocm = handover._SaleChange(order, notify=False)
    ocm._seatdiff['a seat'] += 1
    with pytest.raises(OrderError):
        ocm._create_locks()


# Only the resale channel's orders


@pytest.mark.django_db
@pytest.mark.parametrize('channel', ['web', 'api'])
def test_paid_order_outside_the_resale_channel_is_left_alone(event, ticket, resale_item, channel,
                                                             django_capture_on_commit_callbacks):
    event.organizer.sales_channels.get_or_create(identifier=channel, defaults={'label': channel, 'type': channel})
    o = seller_ticket(event, ticket)
    order = make_order(event, [(resale_item, Decimal('19.50'))], 'OTHER', status=Order.STATUS_PENDING,
                       email='buyer@example.org', channel=channel)
    order.payments.create(provider=PROVIDER, amount=order.total, state=OrderPayment.PAYMENT_STATE_CREATED)
    with django_capture_on_commit_callbacks(execute=True):
        pay(order)
    with django_capture_on_commit_callbacks(execute=True):
        assert reconcile(now()) == 0
    assert reload(order).status == Order.STATUS_PAID
    assert reload(o).state == ResaleOffer.STATE_OFFERED
    assert not order.all_logentries().filter(action_type__startswith=PLUGIN).exists()


# The resale products of a resale order, whatever the map says now


@pytest.mark.django_db
@pytest.mark.parametrize('retried', [False, True])
def test_another_product_of_a_resale_order_is_left_alone(event, ticket, resale_item, retried,
                                                         django_capture_on_commit_callbacks):
    """A product added in the checkout (cross-selling) or by the organiser
    has no offer to take: the resale ticket is handed over all the same."""
    o = seller_ticket(event, ticket)
    order = buyer_order(event, resale_item)
    poster = event.items.create(name='Poster', default_price=Decimal('5.00'), admission=False)
    quota = event.quotas.create(name='Posters', size=10)
    quota.items.add(poster)
    OrderPosition.objects.create(order=order, item=poster, price=Decimal('5.00'))
    with django_capture_on_commit_callbacks(execute=True):
        if retried:
            Order.objects.filter(pk=order.pk).update(status=Order.STATUS_PAID)
            assert reconcile(now()) == 1
        else:
            pay(order)
        assert reconcile(now()) == 0
    order = reload(order)
    assert order.status == Order.STATUS_PAID
    assert reload(o).buyer_position == order.positions.get(item=resale_item)
    assert not logged(order, 'handover_failed').exists()
    assert reload(quota).size == 10


@pytest.mark.django_db
def test_a_resale_order_without_resale_products_is_not_gone(event, ticket, resale_item,
                                                            django_capture_on_commit_callbacks):
    seller_ticket(event, ticket)
    order = buyer_order(event, ticket)
    with django_capture_on_commit_callbacks(execute=True):
        pay(order)
        assert reconcile(now()) == 0
    assert reload(order).status == Order.STATUS_PAID


@pytest.mark.django_db
@pytest.mark.parametrize('offered', [True, False])
def test_unmapped_product_of_an_unpaid_order_is_still_a_resale_ticket(event, ticket, resale_item, offered,
                                                                      django_capture_on_commit_callbacks):
    """The organiser takes the product out of the map while a buyer's order
    holds it: the seller's ticket is handed over, or the buyer's order is
    gone. Never two valid tickets."""
    o = seller_ticket(event, ticket)
    order = buyer_order(event, resale_item)
    if not offered:
        offers.withdraw(o, forced=True)
    event.settings.resale_map = '{}'
    with django_capture_on_commit_callbacks(execute=True):
        pay(order)
    if offered:
        assert reload(o).buyer_position == order.positions.get()
        assert seller_position(o).blocked == [BLOCK_SOLD]
    else:
        assert reload(order).status == Order.STATUS_CANCELED
        assert order.refunds.get().amount == Decimal('19.50')


@pytest.mark.django_db
def test_periodic_run_hands_over_an_unmapped_product_but_not_an_add_on(event, ticket, resale_item):
    o = seller_ticket(event, ticket)
    order = buyer_order(event, resale_item)
    locker = event.items.create(name='Locker', default_price=Decimal('0.00'), admission=False)
    OrderPosition.objects.create(order=order, item=locker, price=Decimal('0.00'), addon_to=order.positions.get())
    Order.objects.filter(pk=order.pk).update(status=Order.STATUS_PAID)
    event.settings.resale_map = '{}'
    assert reconcile(now()) == 1
    assert reload(o).buyer_position == order.positions.get(addon_to=None)
    assert reconcile(now()) == 0
    assert reload(order).status == Order.STATUS_PAID


# The plugin unticked while something is left to settle


def untick(event):
    event.plugins = 'tests.testdummy'
    event.save()


@pytest.mark.django_db
def test_periodic_run_hands_over_with_the_plugin_unticked(event, ticket, resale_item):
    o = seller_ticket(event, ticket)
    order = buyer_order(event, resale_item)
    untick(event)
    order = pay(order)
    # Without the plugin no receiver hears the payment.
    assert reload(o).state == ResaleOffer.STATE_OFFERED
    periodic_task.send(sender=None)
    assert reload(o).buyer_position == order.positions.get()
    assert seller_position(o).blocked == [BLOCK_SOLD]


@pytest.mark.django_db
def test_a_failure_with_the_plugin_unticked_still_notifies(event, ticket, resale_item, monkeypatch):
    seller_ticket(event, ticket)
    order = buyer_order(event, resale_item)
    untick(event)
    order = pay(order)
    fail_commit(monkeypatch)
    reconcile(now())
    entry = logged(order, 'handover_failed').get()
    assert entry.action_type in get_all_notification_types(entry.event)


@pytest.mark.django_db
def test_nothing_new_starts_with_the_plugin_unticked(event, ticket, resale_item):
    pos = make_order(event, [(ticket, Decimal('19.50'))], 'SELL1').positions.get()
    assert offers.can_offer(pos)
    ResaleAlert.objects.create(event=event, email='a@example.org', locale='en').items.add(resale_item)
    o = seller_ticket(event, ticket, 'SELL2')
    untick(event)
    assert not offers.can_offer(reload(pos))
    djmail.outbox = []
    offers.notify_alerts.apply(args=(event.pk, resale_item.pk, seller_position(o).order_id, o.position_id), throw=True)
    assert djmail.outbox == []


# Test mode


@pytest.mark.django_db
@pytest.mark.parametrize('test_buyer', [True, False])
def test_a_hand_over_never_mixes_test_and_real_orders(event, ticket, resale_item, test_buyer,
                                                      django_capture_on_commit_callbacks):
    older = seller_ticket(event, ticket, 'SELL1')
    same = seller_ticket(event, ticket, 'SELL2')
    Order.objects.filter(pk=seller_position(older).order_id).update(testmode=not test_buyer)
    Order.objects.filter(pk=seller_position(same).order_id).update(testmode=test_buyer)
    orders = [buyer_order(event, resale_item, code) for code in ('BUY1', 'BUY2')]
    Order.objects.filter(pk__in=[o.pk for o in orders]).update(testmode=test_buyer)
    with django_capture_on_commit_callbacks(execute=True):
        for order in orders:
            pay(reload(order))
    assert reload(same).buyer_position.order == orders[0]
    assert reload(orders[1]).status == Order.STATUS_CANCELED
    assert reload(older).state == ResaleOffer.STATE_OFFERED
    assert not seller_position(older).blocked


# Failures notify once


def fail_commit(monkeypatch, orders=None):
    """Makes the change of the seller's order fail: of `orders`, or of every
    order."""
    real = OrderChangeManager.commit

    def commit(self, *args, **kwargs):
        if orders is None or self.order.pk in orders:
            raise RuntimeError('boom')
        return real(self, *args, **kwargs)

    monkeypatch.setattr(OrderChangeManager, 'commit', commit)


@pytest.mark.django_db
def test_failure_notifies_once_per_ticket_until_it_succeeds(event, ticket, resale_item, monkeypatch):
    o = seller_ticket(event, ticket, 'SELL1')
    fail_commit(monkeypatch)
    buyer = pay(buyer_order(event, resale_item))
    assert reconcile(now()) == 1
    assert reconcile(now()) == 1
    assert logged(buyer, 'handover_failed').count() == 1
    monkeypatch.undo()
    reconcile(now())
    assert reload(o).state == ResaleOffer.STATE_SOLD

    # A ticket added later is a new one: its failure notifies again, once.
    OrderPosition.objects.create(order=buyer, item=resale_item, price=Decimal('19.50'))
    seller_ticket(event, ticket, 'SELL2')
    fail_commit(monkeypatch)
    reconcile(now())
    reconcile(now())
    assert logged(buyer, 'handover_failed').count() == 2


@pytest.mark.django_db
def test_failure_of_one_sellers_order_moves_on_to_the_next_offer(event, ticket, resale_item, monkeypatch):
    oldest = seller_ticket(event, ticket, 'SELL1')
    newer = seller_ticket(event, ticket, 'SELL2')
    fail_commit(monkeypatch, orders={seller_position(oldest).order_id})
    buyer = pay(buyer_order(event, resale_item))
    assert reload(oldest).state == ResaleOffer.STATE_OFFERED
    assert not seller_position(oldest).blocked
    assert reload(newer).buyer_position == buyer.positions.get()
    assert not logged(buyer, 'handover_failed').exists()


@pytest.mark.django_db
def test_ticket_added_after_the_hand_over_without_an_offer_notifies_once(event, ticket, resale_item,
                                                                         django_capture_on_commit_callbacks):
    """The order holds a handed-over ticket, so "gone" does not cancel it:
    the organiser is told, once."""
    seller_ticket(event, ticket)
    buyer = pay(buyer_order(event, resale_item))
    OrderPosition.objects.create(order=buyer, item=resale_item, price=Decimal('19.50'))
    for _ in range(2):
        with django_capture_on_commit_callbacks(execute=True):
            reconcile(now())
    assert reload(buyer).status == Order.STATUS_PAID
    assert logged(buyer, 'handover_failed').count() == 1
    assert not logged(buyer, 'gone').exists()


# The "gone" step


@pytest.mark.django_db
def test_failing_gone_step_never_reaches_the_payment(event, resale_item, monkeypatch,
                                                     django_capture_on_commit_callbacks):
    def boom(order_pk):
        raise RuntimeError('boom')

    monkeypatch.setattr(handover, '_gone', boom)
    order = buyer_order(event, resale_item)
    with django_capture_on_commit_callbacks(execute=True):
        order = pay(order)
    assert order.status == Order.STATUS_PAID


def LATER():
    """A periodic run past the margin that leaves a "gone" refund in flight
    alone."""
    return now() + timedelta(minutes=11)


class Crash(BaseException):
    """The process dies."""


@pytest.mark.django_db
def test_periodic_run_refunds_a_gone_order_left_unrefunded(event, resale_item, monkeypatch,
                                                           django_capture_on_commit_callbacks):
    """A process that died after the "gone" cancel, before the refund: the
    next run refunds it and tells the buyer, once."""
    def crash(*args, **kwargs):
        raise Crash()

    monkeypatch.setattr(handover, '_try_auto_refund', crash)
    order = buyer_order(event, resale_item)
    djmail.outbox = []
    with pytest.raises(Crash):
        with django_capture_on_commit_callbacks(execute=True):
            pay(order)
    order = reload(order)
    assert order.status == Order.STATUS_CANCELED
    assert not order.refunds.exists()
    monkeypatch.undo()

    reconcile(LATER())
    reconcile(LATER())
    assert order.refunds.get().amount == Decimal('19.50')
    assert len([m for m in djmail.outbox if 'no longer available' in m.subject]) == 1
    assert logged(order, 'gone').count() == 1


@pytest.mark.django_db
def test_periodic_run_leaves_a_gone_order_whose_refund_was_requested(event, resale_item, monkeypatch,
                                                                     django_capture_on_commit_callbacks):
    order = buyer_order(event, resale_item)
    order.payments.update(provider='manual')
    with django_capture_on_commit_callbacks(execute=True):
        pay(order)
    called = []
    monkeypatch.setattr(handover, '_try_auto_refund', lambda *a, **k: called.append(a))
    reconcile(LATER())
    assert called == []


def gone_unrefunded(event, resale_item, monkeypatch, capture, code='BUY1'):
    """A "gone" order whose process died before the refund."""
    def crash(*args, **kwargs):
        raise Crash()

    with monkeypatch.context() as m:
        m.setattr(handover, '_try_auto_refund', crash)
        order = buyer_order(event, resale_item, code)
        with pytest.raises(Crash):
            with capture(execute=True):
                pay(order)
    return reload(order)


@pytest.mark.django_db
def test_periodic_run_leaves_a_gone_refund_in_flight_alone(event, resale_item, monkeypatch,
                                                           django_capture_on_commit_callbacks):
    """The "gone" step commits the cancel before it refunds: a run in that
    window does not refund as well."""
    order = gone_unrefunded(event, resale_item, monkeypatch, django_capture_on_commit_callbacks)
    called = []
    monkeypatch.setattr(handover, '_try_auto_refund', lambda *a, **k: called.append(a))
    assert reconcile(now() + timedelta(minutes=9)) == 0
    assert called == []
    assert reconcile(LATER()) == 1
    assert len(called) == 1
    assert order.pk


@pytest.mark.django_db
def test_refund_made_after_the_query_is_not_made_again(event, resale_item, monkeypatch,
                                                       django_capture_on_commit_callbacks):
    order = gone_unrefunded(event, resale_item, monkeypatch, django_capture_on_commit_callbacks)
    real = handover._unrefunded_gone

    def refunded_meanwhile(*args, **kwargs):
        found = list(real(*args, **kwargs))
        # The live "gone" step refunds between the query and the lock.
        order.refunds.create(provider=PROVIDER, amount=Decimal('19.50'), state=OrderRefund.REFUND_STATE_DONE,
                             source=OrderRefund.REFUND_SOURCE_BUYER)
        return found

    monkeypatch.setattr(handover, '_unrefunded_gone', refunded_meanwhile)
    called = []
    monkeypatch.setattr(handover, '_try_auto_refund', lambda *a, **k: called.append(a))
    djmail.outbox = []
    reconcile(LATER())
    assert called == []
    assert order.refunds.count() == 1
    assert not [m for m in djmail.outbox if 'no longer available' in m.subject]


@pytest.mark.django_db
def test_gone_order_with_nothing_left_to_refund_is_not_told_again(event, resale_item, monkeypatch,
                                                                  django_capture_on_commit_callbacks):
    """A payment voided by hand, without a refund: nothing is left to
    refund, and the "gone" email is not sent on every run."""
    order = gone_unrefunded(event, resale_item, monkeypatch, django_capture_on_commit_callbacks)
    order.payments.update(state=OrderPayment.PAYMENT_STATE_CANCELED)
    assert order.pending_sum == 0
    called = []
    monkeypatch.setattr(handover, '_try_auto_refund', lambda *a, **k: called.append(a))
    djmail.outbox = []
    reconcile(LATER())
    reconcile(LATER())
    assert called == []
    assert not [m for m in djmail.outbox if 'no longer available' in m.subject]


@pytest.mark.django_db
def test_retried_refund_is_not_made_again_after_a_crash_past_the_provider(event, resale_item, monkeypatch,
                                                                          django_capture_on_commit_callbacks):
    """The retry commits its marker before it calls the provider, outside
    its transaction: a process that dies after the provider refunded is not
    refunded again by the next run."""
    order = gone_unrefunded(event, resale_item, monkeypatch, django_capture_on_commit_callbacks)
    real = handover._try_auto_refund
    calls = []

    def refund_then_crash(*args, **kwargs):
        calls.append(args)
        real(*args, **kwargs)
        raise Crash()

    monkeypatch.setattr(handover, '_try_auto_refund', refund_then_crash)
    with pytest.raises(Crash):
        reconcile(LATER())
    assert len(calls) == 1
    reconcile(LATER())
    assert len(calls) == 1
    assert order.refunds.get().amount == Decimal('19.50')
    assert logged(order, 'refund_retried').count() == 1


# Failures, each kind once


@pytest.mark.django_db
def test_broken_offer_passed_over_is_reported_once_on_the_sellers_order(event, ticket, resale_item, monkeypatch):
    broken = seller_ticket(event, ticket, 'SELL1')
    seller_ticket(event, ticket, 'SELL2')
    seller_order = seller_position(broken).order
    fail_commit(monkeypatch, orders={seller_order.pk})
    first = pay(buyer_order(event, resale_item, 'BUY1', email='first@example.org'))
    assert first.status == Order.STATUS_PAID
    pay(buyer_order(event, resale_item, 'BUY2', email='second@example.org'))
    reconcile(now())
    entry = logged(seller_order, 'handover_failed').get()
    assert entry.parsed_data['offer'] == broken.pk
    assert entry.parsed_data['step'] == 'sale'
    assert 'boom' in entry.parsed_data['error']
    assert entry.notification_type is not None


@pytest.mark.django_db
def test_a_different_later_failure_is_reported_once_too(event, resale_item, monkeypatch,
                                                        django_capture_on_commit_callbacks):
    """A hand-over failure has been reported; the "gone" step that follows
    fails too: that is reported as well, once."""
    def timeout(*args, **kwargs):
        raise LockTimeoutException()

    with monkeypatch.context() as m:
        m.setattr(offers, 'lock_objects', timeout)
        order = pay(buyer_order(event, resale_item))

    def broken_cancel(*args, **kwargs):
        raise RuntimeError('cancel broke')

    monkeypatch.setattr(handover, '_cancel_order', broken_cancel)
    for _ in range(2):
        with django_capture_on_commit_callbacks(execute=True):
            reconcile(now())
    entries = logged(order, 'handover_failed').order_by('pk')
    assert [e.parsed_data['step'] for e in entries] == ['hand_over', 'gone']
    assert 'cancel broke' in entries[1].parsed_data['error']


# Invoices


@pytest.mark.django_db
def test_hand_over_reissues_the_sellers_invoice(event, ticket, resale_item):
    from pretix.base.services.invoices import generate_invoice

    event.settings.invoice_generate = 'paid'
    o = seller_ticket(event, ticket)
    seller_order = seller_position(o).order
    first = generate_invoice(seller_order)
    djmail.outbox = []
    pay(buyer_order(event, resale_item))
    invoices = list(seller_order.invoices.order_by('pk'))
    assert len(invoices) == 3
    assert invoices[0] == first
    assert invoices[1].is_cancellation and invoices[1].refers == first
    assert not invoices[2].is_cancellation
    assert [line.description for line in invoices[2].lines.all() if 'Resale charge' in line.description]
    assert len([m for m in djmail.outbox if m.to == ['seller@example.org']]) == 1


# The seller's order, under concurrency


@pytest.mark.django_db(transaction=True)
def test_race_seller_cancel_during_hand_over_never_sells_a_cancelled_order(event, ticket, resale_item,
                                                                           monkeypatch):
    """The seller cancels while the hand-over checks their ticket. When the
    cancel commits first, the hand-over reads the order cancelled, and the
    buyer is cancelled and refunded at once. When each waits on what the
    other holds, PostgreSQL ends one of them: either the cancel fails and the
    ticket is sold on a paid order, or the hand-over fails, is logged, and
    the next periodic run cancels and refunds the buyer. Never a sale on a
    cancelled order."""
    needs_postgres()
    o = seller_ticket(event, ticket)
    buyer = buyer_order(event, resale_item)
    seller_order_pk = seller_position(o).order_id

    holding = threading.Event()
    real = handover._lock_ticket

    def slow(*args, **kwargs):
        result = real(*args, **kwargs)
        holding.set()
        time.sleep(HOLD)
        return result

    monkeypatch.setattr(handover, '_lock_ticket', slow)
    errors = run_threads(
        (lambda: pay(Order.objects.get(pk=buyer.pk)), None),
        (lambda: cancel_order(seller_order_pk, send_mail=False), holding),
    )
    assert [e for e in errors if 'deadlock' not in str(e)] == []
    with scopes_disabled():
        offer_ = ResaleOffer.objects.get(pk=o.pk)
        seller_order = Order.objects.get(pk=seller_order_pk)
        buyer = Order.objects.get(pk=buyer.pk)
        if offer_.state == ResaleOffer.STATE_SOLD:
            assert errors and seller_order.status == Order.STATUS_PAID
            assert buyer.status == Order.STATUS_PAID
            assert not logged(buyer, 'handover_failed').exists()
        else:
            assert errors == []
            failed = logged(buyer, 'handover_failed').first()
            if failed is None:
                assert logged(buyer, 'gone').count() == 1
            else:
                assert 'deadlock' in failed.parsed_data['error']
                assert buyer.status == Order.STATUS_PAID
            reconcile(now())
            buyer = Order.objects.get(pk=buyer.pk)
            assert ResaleOffer.objects.get(pk=o.pk).state == ResaleOffer.STATE_WITHDRAWN
            assert seller_order.status == Order.STATUS_CANCELED
            assert buyer.status == Order.STATUS_CANCELED
            assert buyer.refunds.get().amount == Decimal('19.50')


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('meanwhile', ['sold', 'stopped'])
def test_race_a_ticket_sells_or_an_alert_stops_while_it_is_mailed(event, ticket, resale_item, monkeypatch,
                                                                  meanwhile):
    """Mailing the alerts holds up no sale, not even to an address that has
    an alert itself, and an alert is stopped while its mail is on its way."""
    needs_postgres()
    o = seller_ticket(event, ticket)
    buyer = buyer_order(event, resale_item)
    alert = ResaleAlert.objects.create(event=event, email=buyer.email, locale='en')
    alert.items.add(resale_item)
    holding = threading.Event()
    real, mail_alert, mailed = offers.send_alert_mail, offers._mail_alert, []

    def slow(*args, **kwargs):
        # The notice is stored, its transaction open.
        holding.set()
        time.sleep(HOLD)
        return real(*args, **kwargs)

    def outcome(*args):
        try:
            mailed.append(mail_alert(*args))
        except Exception as e:
            # A deadlock, which the task's next try would hide.
            mailed.append(e)
            raise
        return mailed[-1]

    monkeypatch.setattr(offers, 'send_alert_mail', slow)
    monkeypatch.setattr(offers, '_mail_alert', outcome)
    errors = run_threads(
        (lambda: offers.notify_alerts.apply(
            args=(event.pk, resale_item.pk, seller_position(o).order_id, o.position_id)), None),
        (lambda: pay(Order.objects.get(pk=buyer.pk)) if meanwhile == 'sold' else
         ResaleAlert.delete_all(ResaleAlert.objects.filter(pk=alert.pk)), holding),
    )
    assert errors == []
    assert mailed == [True]
    assert not ResaleAlert.objects.exists() and not ResaleAlertNotice.objects.exists()
    if meanwhile == 'sold':
        assert reload(o).state == ResaleOffer.STATE_SOLD
        assert not logged(buyer, 'handover_failed').exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('step', ['hand_over', 'withdraw', 'stop_alert'])
def test_a_resale_step_holds_up_no_other_order(event, ticket, resale_item, monkeypatch, organizer, step):
    """Each locks its own rows. Locking the event would make every order of
    the shop wait, as each points at it."""
    needs_postgres()
    o = seller_ticket(event, ticket)
    alert = ResaleAlert.objects.create(event=event, email='a@example.org', locale='en')
    # Straight at the rows: the quota's lock has a part of its own on the event, which orders share.
    monkeypatch.setattr(offers, 'lock_objects', lambda *args, **kwargs: None)
    held, done = threading.Event(), threading.Event()
    waited = []

    def hold():
        with scope(organizer=organizer), transaction.atomic():
            if step == 'hand_over':
                assert handover._lock_offer(o.pk)
            elif step == 'withdraw':
                offers.withdraw(o)
            else:
                ResaleAlert.delete_all(ResaleAlert.objects.filter(pk=alert.pk))
            held.set()
            done.wait(5)

    def shop():
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '1s'")
                Event.objects.select_for_update(no_key=True, of=('self',)).get(pk=event.pk)
            waited.append(False)
        except Exception as e:
            waited.append(str(e))
        finally:
            done.set()

    assert run_threads((hold, None), (shop, held)) == []
    assert waited == [False]
