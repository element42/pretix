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
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
import responses
from django.utils import translation
from django.utils.timezone import now
from django_scopes import scope

from pretix.api.webhooks import get_all_webhook_events
from pretix.base.models import Event, Order, OrderPosition, Organizer
from pretix.base.services.placeholders import PlaceholderContext
from pretix.plugins.resale.models import ResaleAlert, ResaleOffer
from pretix.plugins.resale.settings import turn_on

PLUGIN = 'pretix.plugins.resale'
EVENT_DATE = datetime(2030, 2, 1, 20, 0, tzinfo=timezone.utc)
NOTE = 'You can only resell your ticket through us, from your order page: '


@pytest.fixture
def organizer():
    return Organizer.objects.create(name='Dummy', slug='dummy')


@pytest.fixture
def event(organizer):
    return Event.objects.create(
        organizer=organizer, name='Dummy', slug='dummy', date_from=EVENT_DATE, live=True,
        plugins=PLUGIN, presale_start=datetime(2030, 1, 10, 15, 0, tzinfo=timezone.utc),
    )


@pytest.fixture(autouse=True)
def organizer_scope(organizer):
    with scope(organizer=organizer):
        yield


@pytest.fixture
def ticket(event):
    return event.items.create(name='Ticket', default_price=Decimal('25.00'), admission=True)


@pytest.fixture
def order(event):
    return Order.objects.create(
        code='FOO', event=event, email='seller@example.org', status=Order.STATUS_PAID, datetime=now(),
        expires=now() + timedelta(days=10), total=Decimal('25.00'), locale='en',
        sales_channel=event.organizer.sales_channels.get(identifier='web'),
    )


def render(event, order, text):
    return PlaceholderContext(event=event, order=order).format(text)


@pytest.mark.django_db
def test_placeholder_in_paid_email_when_on(event, order):
    turn_on(event)
    text = render(event, order, 'Paid.\n{resale_note}')
    assert text.startswith('Paid.\n' + NOTE + 'http')
    assert '/order/FOO/' in text
    with translation.override('nl'):
        assert render(event, order, '{resale_note}').startswith('Je kunt je ticket alleen via ons doorverkopen')


@pytest.mark.django_db
def test_placeholder_empty_when_off(event, order):
    assert event.settings.resale_enabled is False
    assert render(event, order, 'Paid.{resale_note}') == 'Paid.'


@pytest.mark.django_db
def test_log_entries_display(event, order):
    shown = {}
    for action in ('offered', 'alerted', 'withdrawn', 'sold', 'refunded', 'refund_failed', 'handover_failed', 'gone',
                   'seller_cancelled_after_sale', 'buyer_cancelled_after_sale', 'bought', 'late_payment_refunded', 'refund_retried',
                   'late_payment_left', 'failed'):
        with translation.override('en'):
            shown[action] = str(order.log_action(PLUGIN + '.' + action).display())
    assert shown['offered'] == 'Resale: the ticket was offered for resale.'
    assert shown['refund_failed'] == 'Resale: the refund failed.'
    assert all(text.startswith('Resale: ') for text in shown.values())
    with translation.override('nl'):
        assert not str(order.log_action(PLUGIN + '.sold').display()).startswith('Resale: ')


@pytest.mark.django_db
def test_webhook_events_registered_and_sent_on_refund_failure(event, order, django_capture_on_commit_callbacks):
    events = get_all_webhook_events()
    assert {a: str(events[PLUGIN + '.' + a].verbose_name) for a in ('sold', 'refund_failed', 'handover_failed')} == {
        'sold': 'Resale: ticket sold',
        'refund_failed': 'Resale: refund failed',
        'handover_failed': 'Resale: hand-over failed',
    }
    with responses.RequestsMock() as rsps:
        rsps.add(responses.POST, 'https://ntfy.example/resale', status=200)
        webhook = event.organizer.webhooks.create(
            enabled=True, target_url='https://ntfy.example/resale', all_events=True)
        webhook.listeners.create(action_type=PLUGIN + '.refund_failed')
        with django_capture_on_commit_callbacks(execute=True):
            entry = order.log_action(PLUGIN + '.refund_failed')
        assert len(rsps.calls) == 1
        body = rsps.calls[0].request.body
        assert json.loads(body.decode() if isinstance(body, bytes) else body) == {
            'notification_id': entry.pk, 'organizer': 'dummy', 'event': 'dummy', 'code': 'FOO',
            'action': PLUGIN + '.refund_failed',
        }


@pytest.mark.django_db
def test_shredder_deletes_alerts_only(event, ticket, order):
    alert = ResaleAlert.objects.create(event=event, email='fan@example.org', locale='nl')
    alert.items.add(ticket)
    other = Event.objects.create(organizer=event.organizer, name='Other', slug='other', date_from=EVENT_DATE)
    kept = ResaleAlert.objects.create(event=other, email='fan@example.org', locale='nl')
    position = OrderPosition.objects.create(order=order, item=ticket, price=Decimal('25.00'))
    offer = ResaleOffer.objects.create(
        event=event, position=position, resale_item=ticket, item=ticket, price=position.price,
        refund_amount=Decimal('23.00'))
    shredder = event.get_data_shredders()['resale_alerts']
    assert str(shredder.verbose_name) == 'Resale alerts'
    shredder.shred_data()
    assert not ResaleAlert.objects.filter(event=event).exists()
    assert ResaleAlert.objects.filter(pk=kept.pk).exists()
    assert ResaleOffer.objects.filter(pk=offer.pk).exists()
