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
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from pretix.base.channels import get_all_sales_channel_types
from pretix.base.models import Event, Order, OrderPosition, Organizer
from pretix.base.notifications import get_all_notification_types
from pretix.plugins.resale.channels import (
    ResaleSalesChannelType, ensure_channel,
)
from pretix.plugins.resale.models import ResaleAlert, ResaleOffer
from pretix.plugins.resale.settings import (
    MAIL_OFFERED, resale_item_ids, resale_map, turn_on, window, window_open,
)

PLUGIN = 'pretix.plugins.resale'
SALE_START = datetime(2030, 1, 10, 15, 0, tzinfo=timezone.utc)
EVENT_DATE = datetime(2030, 2, 1, 20, 0, tzinfo=timezone.utc)
EVENT_END = datetime(2030, 2, 2, 4, 0, tzinfo=timezone.utc)


@pytest.fixture
def organizer():
    return Organizer.objects.create(name='Dummy', slug='dummy')


@pytest.fixture
def event(organizer):
    return Event.objects.create(
        organizer=organizer, name='Dummy', slug='dummy', date_from=EVENT_DATE, live=True,
        presale_start=SALE_START, plugins=PLUGIN,
    )


@pytest.fixture(autouse=True)
def organizer_scope(request):
    # A test without the database (the email texts) needs no scope.
    if request.node.get_closest_marker('django_db') is None:
        yield
        return
    with scope(organizer=request.getfixturevalue('organizer')):
        yield


@pytest.fixture
def ticket(event):
    return event.items.create(name='Ticket', default_price=Decimal('25.00'), admission=True)


@pytest.fixture
def resale_item(event):
    return event.items.create(name='Resale ticket', default_price=Decimal('25.00'), admission=True)


def _order(event, code, channel='web', status=Order.STATUS_PAID):
    return Order.objects.create(
        code=code, event=event, email='seller@example.org', status=status, datetime=now(),
        expires=now() + timedelta(days=10), total=Decimal('25.00'), locale='en',
        sales_channel=event.organizer.sales_channels.get(identifier=channel),
    )


@pytest.fixture
def position(event, ticket):
    return OrderPosition.objects.create(order=_order(event, 'FOO'), item=ticket, price=Decimal('25.00'))


def _offer(event, position, resale_item, **kwargs):
    return ResaleOffer.objects.create(
        event=event, position=position, resale_item=resale_item, item=position.item, price=position.price,
        refund_amount=Decimal('23.00'), **kwargs
    )


@pytest.mark.django_db
def test_one_open_offer_per_position(event, position, resale_item):
    first = _offer(event, position, resale_item)
    assert first.state == ResaleOffer.STATE_OFFERED
    with pytest.raises(IntegrityError), transaction.atomic():
        _offer(event, position, resale_item)


@pytest.mark.django_db
def test_withdrawn_offer_allows_a_new_one(event, position, resale_item):
    first = _offer(event, position, resale_item)
    first.state = ResaleOffer.STATE_WITHDRAWN
    first.save()
    second = _offer(event, position, resale_item)
    assert list(ResaleOffer.objects.filter(position=position)) == [first, second]
    assert {s for s, _ in ResaleOffer.STATE_CHOICES} == {
        'offered', 'withdrawn', 'sold', 'refunding', 'refunded', 'refund_failed',
    }


@pytest.mark.django_db
def test_alert_email_is_stored_lower_cased_and_unique_per_event(event, organizer):
    alert = ResaleAlert.objects.create(event=event, email='  Fan@Example.ORG ', locale='nl')
    alert.refresh_from_db()
    assert alert.email == 'fan@example.org'
    assert len(alert.token) == 40
    with pytest.raises(IntegrityError), transaction.atomic():
        ResaleAlert.objects.create(event=event, email='FAN@example.org', locale='en')
    other = Event.objects.create(organizer=organizer, name='Other', slug='other', date_from=EVENT_DATE)
    second = ResaleAlert.objects.create(event=other, email='fan@example.org', locale='en')
    assert second.token != alert.token


@pytest.mark.django_db
def test_alert_covers_its_products(event, ticket, resale_item):
    beats = event.items.create(name='Other resale ticket', default_price=Decimal('15.00'), admission=True)
    alert = ResaleAlert.objects.create(event=event, email='fan@example.org', locale='nl')
    alert.items.add(resale_item)
    assert list(alert.items.all()) == [resale_item]
    alert.items.add(beats)
    assert set(alert.items.all()) == {resale_item, beats}


@pytest.mark.django_db
def test_defaults(event):
    s = event.settings
    assert s.resale_charge == Decimal('2.00')
    assert s.resale_grace_days == 7
    assert s.resale_enabled is False
    assert s.resale_starts is None
    assert s.resale_ends is None
    assert s.resale_charge_tax_rule is None
    assert resale_map(event) == {}
    assert resale_item_ids(event) == set()


@pytest.mark.django_db
def test_window_defaults_to_presale_start_and_event_end(event):
    assert window(event) == (SALE_START, EVENT_DATE)
    assert not window_open(event, SALE_START - timedelta(seconds=1))
    assert window_open(event, SALE_START)
    assert not window_open(event, EVENT_DATE)

    event.date_to = EVENT_END
    event.save()
    assert window(event) == (SALE_START, EVENT_END)
    assert window_open(event, EVENT_DATE)
    assert not window_open(event, EVENT_END)

    # Set times come first.
    starts, ends = datetime(2030, 1, 20, tzinfo=timezone.utc), datetime(2030, 1, 31, tzinfo=timezone.utc)
    event.settings.resale_starts = starts
    event.settings.resale_ends = ends
    assert window(event) == (starts, ends)
    assert not window_open(event, SALE_START)
    assert window_open(event, starts)

    # Without a start or a presale start, resale runs from now.
    event.settings.delete('resale_starts')
    event.presale_start = None
    event.save()
    start, end = window(event)
    assert abs(start - now()) < timedelta(minutes=1)
    assert end == ends
    assert window_open(event, datetime(2026, 1, 1, tzinfo=timezone.utc))


@pytest.mark.django_db
def test_resale_map_includes_resale_products_themselves(event, ticket, resale_item):
    other_ticket = event.items.create(name='Late ticket', default_price=Decimal('30.00'), admission=True)
    event.settings.resale_map = json.dumps({str(ticket.pk): resale_item.pk, str(other_ticket.pk): resale_item.pk})
    assert resale_map(event) == {ticket.pk: resale_item.pk, other_ticket.pk: resale_item.pk, resale_item.pk: resale_item.pk}
    assert resale_item_ids(event) == {resale_item.pk}


@pytest.mark.django_db
def test_enabling_the_plugin_creates_the_resale_channel_once(organizer):
    with scopes_disabled():
        first = Event.objects.create(organizer=organizer, name='First', slug='first', date_from=EVENT_DATE)
        second = Event.objects.create(organizer=organizer, name='Second', slug='second', date_from=EVENT_DATE)
    assert not organizer.sales_channels.filter(identifier='resale').exists()

    first.enable_plugin(PLUGIN)
    first.save()
    channel = organizer.sales_channels.get(identifier='resale')
    assert (channel.type, str(channel.label)) == ('resale', 'Resale')

    second.enable_plugin(PLUGIN)
    second.save()
    first.disable_plugin(PLUGIN)
    first.enable_plugin(PLUGIN)
    first.save()
    assert list(organizer.sales_channels.filter(identifier='resale')) == [channel]


@pytest.mark.django_db
def test_resale_channel_refuses_late_payments(event, organizer, ticket, monkeypatch):
    t = get_all_sales_channel_types()['resale']
    assert t.accept_late_payments is False
    assert t.presale_cart is True
    assert (t.default_created, t.multiple_allowed, t.discounts_supported) == (False, False, False)
    assert t.required_event_plugin == PLUGIN

    # The fixture's event has the plugin from its creation, without the hook.
    assert ensure_channel(organizer) == ensure_channel(organizer)
    # The ticket has room, so the expiry is the only reason to refuse.
    event.quotas.create(name='Tickets', size=10).items.add(ticket)
    event.settings.payment_term_accept_late = True
    order = _order(event, 'LATE', channel='resale', status=Order.STATUS_EXPIRED)
    OrderPosition.objects.create(order=order, item=ticket, price=Decimal('25.00'))
    assert str(order._can_be_paid()) == (
        'The payment can not be accepted as the order is expired and you configured that no late '
        'payments should be accepted in the payment settings.'
    )

    # A channel that keeps the event's setting would accept it.
    monkeypatch.setattr(ResaleSalesChannelType, 'accept_late_payments', None)
    assert order._can_be_paid() is True


@pytest.mark.django_db
@pytest.mark.parametrize('raw', ['not json', '[1]', '"{}"', 'null'])
def test_resale_map_that_is_not_an_object_is_empty(event, raw):
    event.settings.resale_map = raw
    assert resale_map(event) == {}
    assert resale_item_ids(event) == set()


@pytest.mark.django_db
def test_resale_map_drops_entries_that_are_not_ids(event, ticket, resale_item):
    event.settings.resale_map = json.dumps({'x': 1, '2': None, str(ticket.pk): resale_item.pk, '7': 'y'})
    assert resale_map(event) == {ticket.pk: resale_item.pk, resale_item.pk: resale_item.pk}


@pytest.mark.parametrize('language', ['en', 'nl', 'de'])
def test_offered_email_names_the_amount_and_when_it_is_refunded(language):
    text = MAIL_OFFERED[1].localize(language)
    assert '{refund_amount}' in text
    assert '{refund_days}' in text


@pytest.mark.django_db
def test_turning_on_adds_resale_to_the_placed_and_paid_emails(event):
    assert event.settings.mail_sales_channel_placed_paid == ['web']
    turn_on(event)
    turn_on(event)
    event.settings.flush()
    assert event.settings.resale_enabled is True
    assert event.settings.mail_sales_channel_placed_paid == ['web', 'resale']
    assert event.organizer.sales_channels.filter(identifier='resale').count() == 1


@pytest.mark.django_db
def test_notification_types_registered(event, organizer):
    types = get_all_notification_types(event)
    assert str(types['pretix.plugins.resale.refund_failed'].verbose_name) == 'Resale: refund failed'
    assert str(types['pretix.plugins.resale.handover_failed'].verbose_name) == 'Resale: hand-over failed'
    with scopes_disabled():
        other = Event.objects.create(organizer=organizer, name='Other', slug='other', date_from=EVENT_DATE)
    assert 'pretix.plugins.resale.refund_failed' not in get_all_notification_types(other)
