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
# warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU Affero General Public License for more
# details.
#
# You should have received a copy of the GNU Affero General Public License along with this program. If not, see
# <https://www.gnu.org/licenses/>.
"""A sales channel type may refuse payments on expired orders."""
from datetime import timedelta
from decimal import Decimal

import pytest
from django.dispatch import receiver
from django.utils.timezone import now
from django_scopes import scope

from pretix.base import channels
from pretix.base.channels import SalesChannelType
from pretix.base.models import Event, Order, Organizer
from pretix.base.signals import register_sales_channel_types


class RefusingChannel(SalesChannelType):
    identifier = 'refusing'
    verbose_name = 'Refusing'
    default_created = False
    accept_late_payments = False


@pytest.fixture
def refusing_channel():
    def register(sender, **kwargs):
        return [RefusingChannel()]

    channels._ALL_CHANNEL_TYPES = None
    register_sales_channel_types.connect(register, dispatch_uid='test_refusing_channel')
    yield
    register_sales_channel_types.disconnect(dispatch_uid='test_refusing_channel')
    channels._ALL_CHANNEL_TYPES = None


@pytest.fixture
def event(refusing_channel):
    o = Organizer.objects.create(name='Dummy', slug='dummy')
    event = Event.objects.create(organizer=o, name='Dummy', slug='dummy', date_from=now())
    event.settings.payment_term_accept_late = True
    with scope(organizer=o):
        o.sales_channels.create(identifier='refusing', type='refusing', label='Refusing')
        yield event


def make_order(event, channel, status):
    return Order.objects.create(
        code='FOO', event=event, email='dummy@dummy.test', status=status,
        datetime=now() - timedelta(days=10), expires=now() - timedelta(days=1),
        total=Decimal('23.00'),
        sales_channel=event.organizer.sales_channels.get(identifier=channel),
    )


@pytest.mark.django_db
def test_expired_order_in_refusing_channel_cannot_be_paid(event):
    order = make_order(event, 'refusing', Order.STATUS_EXPIRED)
    result = order._can_be_paid()
    assert result is not True
    assert 'expired and you configured that no late payments' in str(result)


@pytest.mark.django_db
def test_pending_order_in_refusing_channel_can_be_paid(event):
    order = make_order(event, 'refusing', Order.STATUS_PENDING)
    assert order._can_be_paid() is True


@pytest.mark.django_db
def test_web_orders_keep_the_event_setting(event):
    order = make_order(event, 'web', Order.STATUS_EXPIRED)
    assert order._can_be_paid() is True
    event.settings.payment_term_accept_late = False
    order = Order.objects.get(pk=order.pk)
    assert order._can_be_paid() is not True
