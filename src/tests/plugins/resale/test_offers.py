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
"""Offering a ticket for resale and withdrawing it: who may offer, what the
offer does to the resale product's quota, the seller's emails, the order
page, and the events that take a ticket off offer or resize the quota."""
import json
import threading
import time
from datetime import timedelta
from decimal import Decimal

import pytest
from bs4 import BeautifulSoup
from django.conf import settings as django_settings
from django.core import mail as djmail
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from pretix.base.models import (
    CartPosition, Event, Order, OrderPosition, Organizer,
)
from pretix.base.notifications import get_all_notification_types
from pretix.base.services.checkin import perform_checkin
from pretix.base.services.locking import LockTimeoutException
from pretix.base.services.orders import (
    OrderChangeManager, OrderError, cancel_order, reactivate_order,
)
from pretix.plugins.resale.models import ResaleOffer
from pretix.plugins.resale.services import offers
from pretix.plugins.resale.services.offers import (
    BLOCK_SOLD, can_offer, offer, sync_quota, withdraw,
)
from pretix.plugins.resale.settings import resale_map

PLUGIN = 'pretix.plugins.resale'
BUSY = 'Someone is buying this ticket right now, so the offer cannot be withdrawn.'


@pytest.fixture
def organizer():
    return Organizer.objects.create(name='Dummy', slug='dummy')


@pytest.fixture
def event(organizer):
    with scopes_disabled():
        e = Event.objects.create(
            organizer=organizer, name='Dummy', slug='dummy', date_from=now() + timedelta(days=30), live=True,
            presale_start=now() - timedelta(days=1), plugins=PLUGIN,
        )
    e.settings.resale_enabled = True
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
    item = event.items.create(name='Beats only (resale)', default_price=Decimal('19.50'), admission=True)
    event.quotas.create(name='Resale', size=0).items.add(item)
    event.settings.resale_map = json.dumps({str(ticket.pk): item.pk})
    return item


def resale_quota(item):
    return item.quotas.get()


def make_order(event, item, code='SELL1', status=Order.STATUS_PAID, locale='en', prices=(Decimal('19.50'),),
               email='seller@example.org'):
    order = Order.objects.create(
        code=code, event=event, email=email, status=status, datetime=now(),
        expires=now() + timedelta(days=10), total=sum(prices), locale=locale,
        sales_channel=event.organizer.sales_channels.get(identifier='web'),
    )
    for price in prices:
        OrderPosition.objects.create(order=order, item=item, price=price)
    return order


@pytest.fixture
def position(event, ticket, resale_item):
    return make_order(event, ticket).positions.get()


def reload(obj):
    return type(obj).objects.get(pk=obj.pk)


def assert_rendered(message):
    """Every placeholder of the plugin's email was supplied."""
    assert '{' not in message.subject
    assert '{' not in message.body


# can_offer: one condition each


@pytest.mark.django_db
def test_can_offer_a_paid_mapped_ticket(position):
    assert can_offer(position)


@pytest.mark.django_db
def test_cannot_offer_unpaid(event, ticket, resale_item):
    pos = make_order(event, ticket, status=Order.STATUS_PENDING).positions.get()
    assert not can_offer(pos)
    with pytest.raises(OrderError):
        offer(pos)


@pytest.mark.django_db
def test_cannot_offer_cancelled(event, ticket, resale_item):
    order = make_order(event, ticket, prices=(Decimal('19.50'), Decimal('19.50')))
    pos = order.positions.first()
    pos.canceled = True
    pos.save()
    assert not can_offer(OrderPosition.all.get(pk=pos.pk))


@pytest.mark.django_db
def test_cannot_offer_blocked(position):
    position.blocked = ['admin']
    position.save()
    assert not can_offer(reload(position))


@pytest.mark.django_db
def test_cannot_offer_checked_in(event, position):
    clist = event.checkin_lists.create(name='Door', all_products=True)
    position.checkins.create(list=clist)
    assert not can_offer(reload(position))


@pytest.mark.django_db
def test_cannot_offer_unmapped(event, resale_item):
    other = event.items.create(name='Bites & Beats', default_price=Decimal('44.50'), admission=True)
    pos = make_order(event, other, prices=(Decimal('44.50'),)).positions.get()
    assert not can_offer(pos)


@pytest.mark.django_db
def test_cannot_offer_price_not_above_charge(event, ticket, resale_item):
    pos = make_order(event, ticket, prices=(Decimal('2.00'),)).positions.get()
    assert not can_offer(pos)
    event.settings.resale_charge = Decimal('1.99')
    assert can_offer(pos)


@pytest.mark.django_db
def test_cannot_offer_outside_window(event, position):
    event.settings.resale_ends = now() - timedelta(minutes=1)
    assert not can_offer(position)
    event.settings.resale_ends = now() + timedelta(days=1)
    assert can_offer(position)
    event.settings.resale_enabled = False
    assert not can_offer(position)


@pytest.mark.django_db
@pytest.mark.parametrize('event_testmode', [True, False])
def test_offers_only_orders_of_the_events_own_mode(event, ticket, resale_item, event_testmode):
    """The page and the alerts show every open offer to every visitor, so a
    test ticket is not offered to real buyers, nor the reverse."""
    event.testmode = event_testmode
    event.save()
    real, test = make_order(event, ticket, 'REAL1'), make_order(event, ticket, 'TEST1')
    Order.objects.filter(pk=test.pk).update(testmode=True)
    assert can_offer(reload(real.positions.get())) is not event_testmode
    assert can_offer(reload(test.positions.get())) is event_testmode


@pytest.mark.django_db
def test_cannot_offer_once_the_resale_page_is_closed(event, position):
    """The page sells nothing once the shop's sale has ended or its last
    payment date has passed, so no ticket is offered either."""
    event.presale_end = now() - timedelta(minutes=1)
    event.save()
    assert not can_offer(position)
    with pytest.raises(OrderError):
        offer(position)
    event.presale_end = None
    event.save()
    assert can_offer(position)
    event.settings.payment_term_last = (now() - timedelta(days=2)).date().isoformat()
    assert not can_offer(position)


@pytest.mark.django_db
def test_cannot_offer_twice(position):
    offer(position)
    assert not can_offer(position)
    with pytest.raises(OrderError):
        offer(position)
    assert ResaleOffer.objects.filter(position=position).count() == 1


# Offering and withdrawing


@pytest.mark.django_db
def test_offer_sets_refund_amount_and_grows_the_quota(position, resale_item):
    before = resale_quota(resale_item).size
    o = offer(position)
    assert o.state == ResaleOffer.STATE_OFFERED
    assert o.refund_amount == Decimal('17.50')
    assert o.resale_item == resale_item
    assert resale_quota(resale_item).size == before + 1
    assert position.order.all_logentries().filter(action_type='pretix.plugins.resale.offered').count() == 1


@pytest.mark.django_db
def test_offer_sends_the_offered_email_in_the_orders_locale(event, ticket, resale_item):
    pos = make_order(event, ticket, locale='nl').positions.get()
    djmail.outbox = []
    offer(pos)
    assert len(djmail.outbox) == 1
    message = djmail.outbox[0]
    assert message.to == ['seller@example.org']
    assert_rendered(message)
    # The amount in the order's language, Dutch: a decimal comma.
    assert '17,50' in message.body
    assert '7 ' in message.body
    assert pos.order.code in message.body
    assert '/order/{}/{}/'.format(pos.order.code, pos.order.secret) in message.body


@pytest.mark.django_db
def test_withdraw_shrinks_the_quota_and_emails(position, resale_item):
    o = offer(position)
    assert resale_quota(resale_item).size == 1
    djmail.outbox = []
    withdraw(o)
    assert reload(o).state == ResaleOffer.STATE_WITHDRAWN
    assert resale_quota(resale_item).size == 0
    assert len(djmail.outbox) == 1
    assert_rendered(djmail.outbox[0])
    assert 'no longer offered for resale' in djmail.outbox[0].subject
    assert position.order.all_logentries().filter(action_type='pretix.plugins.resale.withdrawn').count() == 1
    with pytest.raises(OrderError):
        withdraw(reload(o))


@pytest.mark.django_db
def test_withdraw_refused_while_a_cart_holds_the_offer(event, position, resale_item):
    o = offer(position)
    CartPosition.objects.create(
        event=event, cart_id='buyer', item=resale_item, price=Decimal('19.50'),
        expires=now() + timedelta(minutes=10),
    )
    with pytest.raises(OrderError) as e:
        withdraw(o)
    assert str(e.value) == BUSY
    assert reload(o).state == ResaleOffer.STATE_OFFERED
    assert resale_quota(resale_item).size == 1
    # A forced withdraw (a check-in) still takes it.
    withdraw(reload(o), forced=True)
    assert reload(o).state == ResaleOffer.STATE_WITHDRAWN


@pytest.mark.django_db
def test_resale_ticket_can_be_offered_again(event, position, resale_item):
    sold = offer(position)
    buyer = make_order(event, resale_item, code='BUY1', email='buyer@example.org').positions.get()
    sold.state = ResaleOffer.STATE_SOLD
    sold.buyer_position = buyer
    sold.save()
    sync_quota(resale_item)
    assert resale_quota(resale_item).size == 1

    assert can_offer(buyer)
    again = offer(buyer)
    assert again.resale_item == resale_item
    assert again.refund_amount == Decimal('17.50')
    assert resale_quota(resale_item).size == 2


# Off-offer events on the seller's side


@pytest.fixture
def clist(event):
    return event.checkin_lists.create(name='Door', all_products=True)


@pytest.mark.django_db
def test_checkin_withdraws_without_email(position, resale_item, clist):
    o = offer(position)
    djmail.outbox = []
    perform_checkin(reload(position), clist, {})
    assert reload(o).state == ResaleOffer.STATE_WITHDRAWN
    assert resale_quota(resale_item).size == 0
    assert djmail.outbox == []
    entry = position.order.all_logentries().get(action_type='pretix.plugins.resale.withdrawn')
    assert entry.parsed_data['forced'] is True


@pytest.mark.django_db
def test_failing_withdraw_leaves_the_checkin_standing(position, resale_item, clist, monkeypatch):
    o = offer(position)

    def fail(*args, **kwargs):
        raise LockTimeoutException()

    monkeypatch.setattr(offers, 'withdraw', fail)
    perform_checkin(reload(position), clist, {})
    assert reload(position).checkins.count() == 1
    assert reload(o).state == ResaleOffer.STATE_OFFERED
    failed = position.order.all_logentries().get(action_type='pretix.plugins.resale.failed')
    assert failed.parsed_data['step'] == 'checkin_created'
    assert failed.notification_type is not None


@pytest.mark.django_db
def test_cancelling_the_sellers_order_withdraws(position, resale_item):
    o = offer(position)
    djmail.outbox = []
    cancel_order(position.order.pk, send_mail=False)
    assert reload(o).state == ResaleOffer.STATE_WITHDRAWN
    assert resale_quota(resale_item).size == 0
    assert djmail.outbox == []


@pytest.mark.django_db
def test_cancelling_the_position_by_order_change_withdraws(event, ticket, resale_item):
    order = make_order(event, ticket, prices=(Decimal('19.50'), Decimal('19.50')))
    first, second = order.positions.order_by('pk')
    o = offer(first)
    kept = offer(second)
    ocm = OrderChangeManager(reload(order), notify=False)
    ocm.cancel(OrderPosition.objects.get(pk=first.pk))
    ocm.commit()
    assert reload(o).state == ResaleOffer.STATE_WITHDRAWN
    assert reload(kept).state == ResaleOffer.STATE_OFFERED
    assert resale_quota(resale_item).size == 1


def add_a_locker(event, ocm, position):
    locker = event.items.create(name='Locker', default_price=Decimal('5.00'), admission=False)
    event.quotas.create(name='Lockers', size=10).items.add(locker)
    ocm.add_position(locker, None, Decimal('5.00'))


def block_and_add_a_locker(event, ocm, position):
    ocm.add_block(position, 'admin')
    add_a_locker(event, ocm, position)


def to_another_product(event, ocm, position):
    """At the same price, and resold as the same resale product."""
    other = event.items.create(name='Early bird', default_price=Decimal('19.50'), admission=True)
    event.quotas.create(name='Early', size=10).items.add(other)
    resale = resale_map(event)[position.item_id]
    event.settings.resale_map = json.dumps({str(position.item_id): resale, str(other.pk): resale})
    ocm.change_item(position, other, None)


def to_a_variation(event, ocm, position):
    variation = position.item.variations.create(value='Balcony')
    quota = event.quotas.create(name='Balcony', size=10)
    quota.items.add(position.item)
    quota.variations.add(variation)
    ocm.change_item(position, position.item, variation)


@pytest.mark.django_db
@pytest.mark.parametrize('change,reason,mailed', [
    # The mail says the seller keeps the ticket, which a block belies.
    (lambda event, ocm, position: ocm.add_block(position, 'admin'), 'blocked', False),
    (block_and_add_a_locker, 'not_paid', False),
    (lambda event, ocm, position: ocm.cancel(position), 'cancelled', False),
    (add_a_locker, 'not_paid', True),
    (lambda event, ocm, position: ocm.change_price(position, Decimal('10.00')), 'price_changed', True),
    (to_another_product, 'product_changed', True),
    (to_a_variation, 'product_changed', True),
])
def test_a_change_that_leaves_the_ticket_unsellable_withdraws(event, ticket, resale_item, change, reason, mailed):
    """The seller hears of it when they keep a valid ticket."""
    order = make_order(event, ticket, prices=(Decimal('19.50'), Decimal('19.50')))
    order.payments.create(provider='manual', amount=order.total, state='confirmed')
    position = order.positions.first()
    o = offer(position)
    djmail.outbox = []
    ocm = OrderChangeManager(reload(position.order), notify=False)
    change(event, ocm, reload(position))
    ocm.commit()
    assert reload(o).state == ResaleOffer.STATE_WITHDRAWN
    assert resale_quota(resale_item).size == 0
    entry = position.order.all_logentries().get(action_type='pretix.plugins.resale.withdrawn')
    assert entry.parsed_data['reason'] == reason
    subjects = [m.subject for m in djmail.outbox if m.to == ['seller@example.org']]
    assert subjects == (['Your ticket for Dummy is no longer offered for resale'] if mailed else [])


def offered_entry_searches(o):
    """What checking the offer's ticket reads for its log entry: 'order' for a
    search of one order's log, 'event' for one of the event's whole log."""
    with CaptureQueriesContext(connection) as queries:
        assert offers.unsellable_reason(reload(o)) is None
    return [
        'order' if '"object_id" = ' in q['sql'] else 'event' for q in queries
        if 'FROM "pretixbase_logentry"' in q['sql'] and offers.OFFERED in q['sql']
    ]


@pytest.mark.django_db
def test_a_ticket_on_its_own_order_is_checked_without_the_events_log(event, position, resale_item):
    """The periodic run checks every open offer, and the event's log is long."""
    withdraw(offer(position))
    o = offer(position)
    assert offered_entry_searches(o) == ['order']


@pytest.mark.django_db
@pytest.mark.parametrize('change,reason', [
    (lambda event, ocm, position: ocm.change_price(position, Decimal('10.00')), 'price_changed'),
    (to_another_product, 'product_changed'),
])
def test_a_ticket_split_to_its_own_order_is_still_guarded(event, ticket, resale_item, change, reason):
    """The offer's log entry stays on the order the ticket was offered from."""
    order = make_order(event, ticket, prices=(Decimal('19.50'), Decimal('19.50')))
    order.payments.create(provider='manual', amount=order.total, state='confirmed')
    # An earlier offer of the ticket has an entry of its own.
    earlier = offer(order.positions.first())
    withdraw(earlier)
    o = offer(order.positions.first())
    ocm = OrderChangeManager(reload(order), notify=False)
    ocm.split(OrderPosition.objects.get(pk=o.position_id))
    ocm.commit()
    position = OrderPosition.objects.get(pk=o.position_id)
    assert position.order != order
    assert reload(o).state == ResaleOffer.STATE_OFFERED
    offers.withdraw_unsellable()
    assert reload(o).state == ResaleOffer.STATE_OFFERED
    # Not on the new order, so the event's log is searched after it.
    assert offered_entry_searches(o) == ['order', 'event']

    ocm = OrderChangeManager(position.order, notify=False)
    change(event, ocm, position)
    ocm.commit()
    assert reload(o).state == ResaleOffer.STATE_WITHDRAWN
    entry = position.order.all_logentries().get(action_type='pretix.plugins.resale.withdrawn')
    assert entry.parsed_data['reason'] == reason


@pytest.mark.django_db
def test_a_change_beside_the_offered_ticket_leaves_the_offer(event, ticket, resale_item):
    order = make_order(event, ticket, prices=(Decimal('19.50'), Decimal('19.50')))
    order.payments.create(provider='manual', amount=order.total, state='confirmed')
    first, second = order.positions.all()
    o = offer(first)
    event.settings.resale_charge = Decimal('3.00')
    ocm = OrderChangeManager(reload(order), notify=False)
    ocm.change_price(second, Decimal('10.00'))
    ocm.commit()
    assert reload(o).state == ResaleOffer.STATE_OFFERED


@pytest.fixture
def sold(event, position, resale_item):
    """The seller's ticket sold to a paid buyer's order, as the hand-over
    leaves it."""
    o = offer(position)
    buyer = make_order(event, resale_item, code='BUY1', email='buyer@example.org').positions.get()
    o.state = ResaleOffer.STATE_SOLD
    o.buyer_position = buyer
    o.sold_at = now()
    o.save()
    position.blocked = [BLOCK_SOLD]
    position.price = Decimal('0.00')
    position.save()
    sync_quota(resale_item)
    return o


@pytest.mark.django_db
def test_seller_cancelled_after_sale_is_reported(event, sold, position):
    cancel_order(position.order.pk, send_mail=False)
    entry = position.order.all_logentries().get(action_type='pretix.plugins.resale.seller_cancelled_after_sale')
    assert entry.parsed_data['offer'] == sold.pk
    assert entry.parsed_data['buyer_order'] == 'BUY1'
    assert entry.notification_type is not None
    types = get_all_notification_types(event)
    assert 'pretix.plugins.resale.seller_cancelled_after_sale' in types
    # The sale stands.
    assert reload(sold).state == ResaleOffer.STATE_SOLD


# Buyer-side events


@pytest.mark.django_db
def test_cancelling_the_buyers_order_shrinks_the_quota(sold, resale_item):
    assert resale_quota(resale_item).size == 1
    buyer_order = sold.buyer_position.order
    # Without a fee, only the order's status changes.
    cancel_order(buyer_order.pk, send_mail=False)
    assert OrderPosition.all.get(pk=sold.buyer_position_id).canceled is False
    assert resale_quota(resale_item).size == 0


BUYER_CANCELLED = 'pretix.plugins.resale.buyer_cancelled_after_sale'


@pytest.mark.django_db
def test_buyers_order_cancelled_after_the_hand_over_is_reported_once(event, sold, position):
    """The seller's ticket stays blocked and is refunded, so the seat stays
    empty: the organiser hears of it, on the buyer's order."""
    buyer_order = sold.buyer_position.order
    cancel_order(buyer_order.pk, send_mail=False)
    reactivate_order(reload(buyer_order), force=True)
    cancel_order(buyer_order.pk, send_mail=False)
    entry = buyer_order.all_logentries().get(action_type=BUYER_CANCELLED)
    assert entry.parsed_data['offer'] == sold.pk
    assert entry.parsed_data['seller_order'] == 'SELL1'
    assert entry.notification_type is not None
    assert BUYER_CANCELLED in get_all_notification_types(event)
    assert not position.order.all_logentries().filter(action_type=BUYER_CANCELLED).exists()
    assert reload(sold).state == ResaleOffer.STATE_SOLD


@pytest.mark.django_db
def test_buyers_ticket_cancelled_by_order_change_is_reported(event, ticket, sold, resale_item):
    buyer = sold.buyer_position
    OrderPosition.objects.create(order=buyer.order, item=ticket, price=Decimal('19.50'))
    ocm = OrderChangeManager(reload(buyer.order), notify=False)
    ocm.cancel(OrderPosition.objects.get(pk=buyer.pk))
    ocm.commit()
    assert buyer.order.all_logentries().filter(action_type=BUYER_CANCELLED).count() == 1


@pytest.mark.django_db
def test_a_resold_ticket_is_not_reported_as_the_buyers(event, sold, resale_item):
    """A buyer who sold the ticket on is a seller: only the seller's notice
    applies, as the seat has its next buyer."""
    bought = sold.buyer_position
    next_buyer = make_order(event, resale_item, code='BUY2').positions.get()
    ResaleOffer.objects.create(event=event, position=bought, resale_item=resale_item, refund_amount=Decimal('17.50'),
                               state=ResaleOffer.STATE_SOLD, buyer_position=next_buyer)
    cancel_order(bought.order.pk, send_mail=False)
    actions = list(bought.order.all_logentries().values_list('action_type', flat=True))
    assert 'pretix.plugins.resale.seller_cancelled_after_sale' in actions
    assert BUYER_CANCELLED not in actions


@pytest.mark.django_db
def test_reactivated_buyer_order_grows_it_back(sold, resale_item):
    buyer_order = sold.buyer_position.order
    cancel_order(buyer_order.pk, send_mail=False)
    assert resale_quota(resale_item).size == 0
    reactivate_order(reload(buyer_order), force=True)
    assert resale_quota(resale_item).size == 1


@pytest.mark.django_db
def test_expired_buyer_order_shrinks_the_quota(event, position, resale_item):
    from pretix.base.services.orders import mark_order_expired

    o = offer(position)
    buyer = make_order(event, resale_item, code='BUY2', status=Order.STATUS_PENDING).positions.get()
    o.state = ResaleOffer.STATE_SOLD
    o.buyer_position = buyer
    o.save()
    sync_quota(resale_item)
    assert resale_quota(resale_item).size == 1
    mark_order_expired(buyer.order)
    assert resale_quota(resale_item).size == 0


@pytest.mark.django_db
def test_blocked_display_reason_is_resold(position):
    position.blocked = [BLOCK_SOLD]
    position.save()
    assert [str(r) for r in reload(position).blocked_display_reasons] == ['Resold']


# The order page and its views


def order_url(order):
    return '/dummy/dummy/order/{}/{}/'.format(order.code, order.secret)


def offer_url(order, pos, secret=None):
    return '/dummy/dummy/order/{}/{}/resale/{}/'.format(order.code, secret or order.secret, pos.positionid)


def resale_page_button(doc):
    """The "Resale" buttons in the order's row of buttons, beside "Change details"."""
    return [
        a for a in doc.select('main div.order-actions > a.btn-outline')
        if a['href'] == '/dummy/dummy/resale/' and a.get_text(strip=True) == 'Resale'
    ]


def ticket_row(client, order):
    """The order page's own row for the ticket, and the whole page."""
    content = client.get(order_url(order)).content.decode()
    doc = BeautifulSoup(content, 'lxml')
    rows = [r for r in doc.select('main .rows .row') if 'Beats only' in r.get_text()]
    assert len(rows) == 1, 'the ticket is listed once'
    return rows[0], doc


@pytest.mark.django_db
def test_order_page_shows_resell_offered_and_resold(client, event, position):
    order = position.order
    row, doc = ticket_row(client, order)
    resell = row.select_one('.downloads a.btn-chip')
    assert resell.get_text(strip=True) == 'Resell'
    assert resell['href'] == offer_url(order, position)
    assert not {'row-warning', 'row-danger'} & set(row['class'])
    # No second list of tickets, and no resale-page button without an open offer.
    assert not [h for h in doc.select('main h2') if h.get_text(strip=True) == 'Resale']
    assert not resale_page_button(doc)

    # The confirmation names the refund and when it comes.
    content = client.get(offer_url(order, position)).content.decode()
    assert '17.50' in content
    assert '7 days after the sale' in content
    assert 'stays yours' in content

    response = client.post(offer_url(order, position))
    assert response.status_code == 302
    o = ResaleOffer.objects.get(position=position)
    row, doc = ticket_row(client, order)
    # The status reads under the ticket's name; only the button stands by the downloads.
    assert 'Offered for resale' in [s.get_text(strip=True) for s in row.select('.what .sub')]
    assert 'Offered for resale' not in row.select_one('.downloads').get_text()
    # An open offer tints the row orange.
    assert 'row-warning' in row['class'] and 'row-danger' not in row['class']
    form = row.select_one('.downloads form[method="post"]')
    assert form['action'] == offer_url(order, position) + 'withdraw/'
    assert form.select_one('input[name="csrfmiddlewaretoken"]')
    assert form.select_one('button.btn-chip').get_text(strip=True) == 'Withdraw'
    assert not row.select('a[href="{}"]'.format(offer_url(order, position)))

    response = client.post(offer_url(order, position) + 'withdraw/')
    assert response.status_code == 302
    assert reload(o).state == ResaleOffer.STATE_WITHDRAWN
    row, doc = ticket_row(client, order)
    assert row.select_one('.downloads a.btn-chip').get_text(strip=True) == 'Resell'
    assert not {'row-warning', 'row-danger'} & set(row['class'])

    # Sold: the ticket reads "Resold", without buttons.
    o2 = offer(reload(position))
    o2.state = ResaleOffer.STATE_SOLD
    o2.save()
    position.blocked = [BLOCK_SOLD]
    position.save()
    row, doc = ticket_row(client, order)
    assert 'Resold' in row.get_text()
    assert not row.select('.downloads')
    # A resold ticket's row is tinted red.
    assert 'row-danger' in row['class'] and 'row-warning' not in row['class']
    assert offer_url(order, position) not in str(doc)


@pytest.mark.django_db
def test_offer_view_needs_the_order_secret(client, position):
    order = position.order
    assert client.get(offer_url(order, position, secret='wrong0secret')).status_code == 404
    assert client.post(offer_url(order, position, secret='wrong0secret')).status_code == 404
    assert client.post(offer_url(order, position, secret='wrong0secret') + 'withdraw/').status_code == 404
    assert not ResaleOffer.objects.filter(position=position).exists()


@pytest.mark.django_db
def test_withdraw_view_refused_while_a_cart_holds_the_offer(client, event, position, resale_item):
    order = position.order
    o = offer(position)
    CartPosition.objects.create(
        event=event, cart_id='buyer', item=resale_item, price=Decimal('19.50'),
        expires=now() + timedelta(minutes=10),
    )
    response = client.post(offer_url(order, position) + 'withdraw/', follow=True)
    assert BUSY in response.content.decode()
    assert reload(o).state == ResaleOffer.STATE_OFFERED


# Concurrency, on PostgreSQL

HOLD = 1.5


@pytest.mark.django_db(transaction=True)
def test_race_offer_and_withdraw_on_postgres(event, ticket, resale_item, monkeypatch):
    """A withdraw and an offer of another ticket of the same resale product
    run at once: the offer waits on the quota's lock until the withdraw
    commits, so the quota ends at one place, the one offer left."""
    if 'sqlite3' in django_settings.DATABASES['default']['ENGINE']:
        pytest.skip('the lock needs PostgreSQL (element42/test-postgres.sh)')
    first = make_order(event, ticket).positions.get()
    second = make_order(event, ticket, code='SELL2').positions.get()
    early = offer(first)
    assert resale_quota(resale_item).size == 1

    holding = threading.Event()
    real_send = offers._send

    def slow_send(o, mail_texts):
        real_send(o, mail_texts)
        if o.pk == early.pk:
            # The withdraw is inside its transaction, holding the lock.
            holding.set()
            time.sleep(HOLD)

    monkeypatch.setattr(offers, '_send', slow_send)
    errors, done = [], {}

    def run(name, fn):
        try:
            with scopes_disabled():
                fn()
            done[name] = time.monotonic()
        except Exception as e:
            errors.append(e)
        finally:
            connection.close()

    a = threading.Thread(target=run, args=('withdraw', lambda: withdraw(ResaleOffer.objects.get(pk=early.pk))))
    a.start()
    assert holding.wait(30), 'the withdraw never reached its email'
    started = time.monotonic()
    b = threading.Thread(target=run, args=('offer', lambda: offer(OrderPosition.objects.get(pk=second.pk))))
    b.start()
    a.join(30)
    b.join(30)
    assert not a.is_alive() and not b.is_alive()
    assert errors == []
    # The offer waited for the withdraw's commit.
    assert done['offer'] - started >= HOLD - 0.2
    with scopes_disabled():
        assert resale_quota(resale_item).size == 1
        assert ResaleOffer.objects.filter(state=ResaleOffer.STATE_OFFERED).count() == 1


# Review fixes


@pytest.mark.django_db
def test_cannot_offer_a_non_admission_product(event, ticket, resale_item):
    extra = event.items.create(name='Locker', default_price=Decimal('19.50'), admission=False)
    event.settings.resale_map = json.dumps({str(ticket.pk): resale_item.pk, str(extra.pk): resale_item.pk})
    pos = make_order(event, extra).positions.get()
    assert not can_offer(pos)


@pytest.mark.django_db
def test_cannot_offer_an_add_on(event, ticket, resale_item):
    order = make_order(event, ticket)
    main = order.positions.get()
    addon = OrderPosition.objects.create(order=order, item=ticket, price=Decimal('19.50'), addon_to=main)
    assert can_offer(main)
    assert not can_offer(addon)


@pytest.mark.django_db
def test_changing_the_buyers_product_frees_the_place(event, ticket, sold, resale_item):
    event.quotas.create(name='Tickets', size=10).items.add(ticket)
    assert resale_quota(resale_item).size == 1
    buyer = OrderPosition.objects.get(pk=sold.buyer_position_id)
    ocm = OrderChangeManager(buyer.order, notify=False)
    ocm.change_item(buyer, ticket, None)
    ocm.commit()
    assert reload(buyer).item == ticket
    # No phantom place: the buyer's ticket is no longer the resale product.
    assert resale_quota(resale_item).size == 0


@pytest.mark.django_db
def test_sold_position_cancelled_by_order_change_is_reported_once(event, ticket, sold, position):
    other = OrderPosition.objects.create(order=position.order, item=ticket, price=Decimal('19.50'))
    ocm = OrderChangeManager(reload(position.order), notify=False)
    ocm.cancel(OrderPosition.objects.get(pk=position.pk))
    ocm.commit()
    entries = position.order.all_logentries().filter(action_type='pretix.plugins.resale.seller_cancelled_after_sale')
    assert [e.parsed_data['offer'] for e in entries] == [sold.pk]
    # Another change, then the whole order's cancellation: still one report.
    ocm = OrderChangeManager(reload(position.order), notify=False)
    ocm.change_price(OrderPosition.objects.get(pk=other.pk), Decimal('18.00'))
    ocm.commit()
    cancel_order(position.order.pk, send_mail=False)
    assert entries.count() == 1


@pytest.mark.django_db
def test_order_page_keeps_open_offers_while_resale_is_off(client, event, position):
    order = position.order
    offer(position)
    event.settings.resale_enabled = False
    row, doc = ticket_row(client, order)
    assert 'Offered for resale' in row.get_text()
    assert row.select_one('form[action="{}"]'.format(offer_url(order, position) + 'withdraw/'))


@pytest.mark.django_db
def test_views_refuse_get_for_a_state_change(client, position):
    order = position.order
    client.get(offer_url(order, position))
    assert not ResaleOffer.objects.filter(position=position).exists()
    o = offer(position)
    assert client.get(offer_url(order, position) + 'withdraw/').status_code == 405
    assert reload(o).state == ResaleOffer.STATE_OFFERED


@pytest.mark.django_db(transaction=True)
def test_race_offer_and_order_cancellation_on_postgres(event, ticket, resale_item, monkeypatch):
    """The seller's order is cancelled while one of its tickets is being
    offered: the cancellation waits for the offer's lock on the order, so its
    receiver sees the offer and withdraws it. No offer stays open on a
    cancelled order."""
    if 'sqlite3' in django_settings.DATABASES['default']['ENGINE']:
        pytest.skip('the lock needs PostgreSQL (element42/test-postgres.sh)')
    pos = make_order(event, ticket).positions.get()

    holding = threading.Event()
    real_send = offers._send

    def slow_send(o, mail_texts):
        real_send(o, mail_texts)
        # The offer is inside its transaction, not yet committed.
        holding.set()
        time.sleep(HOLD)

    monkeypatch.setattr(offers, '_send', slow_send)
    errors = []

    def run(fn):
        try:
            with scopes_disabled():
                fn()
        except Exception as e:
            errors.append(e)
        finally:
            connection.close()

    a = threading.Thread(target=run, args=(lambda: offer(OrderPosition.objects.get(pk=pos.pk)),))
    a.start()
    assert holding.wait(30), 'the offer never reached its email'
    b = threading.Thread(target=run, args=(lambda: cancel_order(pos.order_id, send_mail=False),))
    b.start()
    a.join(30)
    b.join(30)
    assert not a.is_alive() and not b.is_alive()
    assert errors == []
    with scopes_disabled():
        assert Order.objects.get(pk=pos.order_id).status == Order.STATUS_CANCELED
        assert not ResaleOffer.objects.filter(state=ResaleOffer.STATE_OFFERED).exists()
        assert resale_quota(resale_item).size == 0


@pytest.mark.django_db
def test_a_receiver_takes_one_lock_for_two_resale_products(event, ticket, resale_item, monkeypatch):
    """One `lock_objects` call per transaction: a cancelled order with
    tickets of two resale products withdraws both under one lock."""
    other = event.items.create(name='Full weekend', default_price=Decimal('39.00'), admission=True)
    other_resale = event.items.create(name='Full weekend (resale)', default_price=Decimal('39.00'), admission=True)
    event.quotas.create(name='Resale weekend', size=0).items.add(other_resale)
    event.settings.resale_map = json.dumps({str(ticket.pk): resale_item.pk, str(other.pk): other_resale.pk})
    order = make_order(event, ticket)
    OrderPosition.objects.create(order=order, item=other, price=Decimal('39.00'))
    for pos in order.positions.all():
        offer(pos)
    assert resale_quota(resale_item).size == 1 and resale_quota(other_resale).size == 1

    calls = []
    real = offers.lock_objects

    def spy(objects, *args, **kwargs):
        calls.append(list(objects))
        return real(objects, *args, **kwargs)

    monkeypatch.setattr(offers, 'lock_objects', spy)
    cancel_order(order.pk, send_mail=False)
    assert len(calls) == 1
    assert {q.pk for q in calls[0]} == {resale_quota(resale_item).pk, resale_quota(other_resale).pk}
    assert not ResaleOffer.objects.filter(state=ResaleOffer.STATE_OFFERED).exists()
    assert resale_quota(resale_item).size == 0 and resale_quota(other_resale).size == 0


@pytest.mark.django_db
def test_order_page_reads_the_orders_offers_once(client, event, ticket, resale_item):
    from django.db import connection as conn
    from django.test.utils import CaptureQueriesContext

    order = make_order(event, ticket, prices=(Decimal('19.50'),) * 3)
    offer(order.positions.first())
    table = ResaleOffer._meta.db_table
    with CaptureQueriesContext(conn) as ctx:
        content = client.get(order_url(order)).content.decode()
    assert content.count('>Resell<') == 2 and 'Offered for resale' in content
    assert len([q for q in ctx.captured_queries if table in q['sql']]) == 1


@pytest.mark.django_db
def test_resale_page_button_while_the_order_has_an_open_offer(client, event, ticket, resale_item):
    order = make_order(event, ticket, prices=(Decimal('19.50'),) * 2)
    first = order.positions.first()
    content = client.get(order_url(order)).content.decode()
    assert not resale_page_button(BeautifulSoup(content, 'lxml'))
    assert '/dummy/dummy/resale/' not in content
    o = offer(first)
    doc = BeautifulSoup(client.get(order_url(order)).content.decode(), 'lxml')
    assert len(resale_page_button(doc)) == 1
    # Not in the order_info panel any more.
    assert not [p for p in doc.select('main .panel.prose-shop') if 'resale page' in p.get_text()]
    withdraw(o)
    content = client.get(order_url(order)).content.decode()
    assert not resale_page_button(BeautifulSoup(content, 'lxml'))
    assert '/dummy/dummy/resale/' not in content


@pytest.mark.django_db
def test_resale_page_button_label_has_its_own_context():
    """"Resale" is also the plugin's name; the button's label is its own
    msgid, in the context "order page button", so it gets its own Dutch."""
    from django.template.loader import get_template

    source = get_template('pretixplugins/resale/order_actions.html').template.source
    assert '{% trans "Resale" context "order page button" %}' in source


@pytest.mark.django_db
def test_resale_page_button_is_rendered_once_per_order(client, event, ticket, resale_item, monkeypatch):
    from pretix.plugins.resale import signals as resale_signals

    order = make_order(event, ticket, prices=(Decimal('19.50'),) * 3)
    offer(order.positions.first())
    names = []
    real = resale_signals.get_template

    def spy(name, *args, **kwargs):
        names.append(name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(resale_signals, 'get_template', spy)
    doc = BeautifulSoup(client.get(order_url(order)).content.decode(), 'lxml')
    assert len(resale_page_button(doc)) == 1
    assert names.count('pretixplugins/resale/order_actions.html') == 1
