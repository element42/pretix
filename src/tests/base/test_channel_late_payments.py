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


class AcceptingChannel(SalesChannelType):
    identifier = 'accepting'
    verbose_name = 'Accepting'
    default_created = False
    accept_late_payments = True


class ClassRegisteredChannel(SalesChannelType):
    # Registered as a class, not an instance: accept_late_payments stays the base class's property.
    identifier = 'classy'
    verbose_name = 'Classy'
    default_created = False


@pytest.fixture
def channel_types():
    def register(sender, **kwargs):
        return [RefusingChannel(), AcceptingChannel(), ClassRegisteredChannel]

    channels._ALL_CHANNEL_TYPES = None
    register_sales_channel_types.connect(register, dispatch_uid='test_late_payment_channels')
    yield
    register_sales_channel_types.disconnect(dispatch_uid='test_late_payment_channels')
    channels._ALL_CHANNEL_TYPES = None


@pytest.fixture
def event(channel_types):
    o = Organizer.objects.create(name='Dummy', slug='dummy')
    event = Event.objects.create(organizer=o, name='Dummy', slug='dummy', date_from=now())
    event.settings.payment_term_accept_late = True
    with scope(organizer=o):
        for identifier in ('refusing', 'accepting', 'classy'):
            o.sales_channels.create(identifier=identifier, type=identifier, label=identifier)
        yield event


def make_order(event, channel, status, code='FOO'):
    return Order.objects.create(
        code=code, event=event, email='dummy@dummy.test', status=status,
        datetime=now() - timedelta(days=10), expires=now() - timedelta(days=1),
        total=Decimal('23.00'),
        sales_channel=event.organizer.sales_channels.get(identifier=channel),
    )


def late_message(event):
    """The 'late' message as _can_be_paid gives it: a web order that the event itself refuses."""
    event.settings.payment_term_accept_late = False
    result = Order.objects.get(pk=make_order(event, 'web', Order.STATUS_EXPIRED, code='LATE').pk)._can_be_paid()
    event.settings.payment_term_accept_late = True
    assert result is not True
    return result


@pytest.mark.django_db
def test_expired_order_in_refusing_channel_cannot_be_paid(event):
    expected = late_message(event)
    order = make_order(event, 'refusing', Order.STATUS_EXPIRED)
    assert order._can_be_paid() == expected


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


@pytest.mark.django_db
def test_accepting_channel_overrides_an_event_that_refuses(event):
    event.settings.payment_term_accept_late = False
    order = make_order(event, 'accepting', Order.STATUS_EXPIRED)
    assert order._can_be_paid() is True


@pytest.mark.django_db
def test_class_registered_channel_keeps_the_event_setting(event):
    expected = late_message(event)
    event.settings.payment_term_accept_late = False
    order = make_order(event, 'classy', Order.STATUS_EXPIRED)
    assert order._can_be_paid() == expected
    event.settings.payment_term_accept_late = True
    order = Order.objects.get(pk=order.pk)
    assert order._can_be_paid() is True
