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
"""The resale product's quota is as large as the offers for sale, whatever
changed it or them."""

# The fixtures of test_page.
# flake8: noqa: F811
from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils.timezone import now

from pretix.base.models import (
    CartPosition, Event, Order, OrderPosition, Quota, Team, User,
)
from pretix.base.signals import periodic_task
from pretix.plugins.resale.forms import ResaleSettingsForm
from pretix.plugins.resale.models import ResaleOffer
from pretix.plugins.resale.services import offers
from pretix.plugins.resale.services.offers import offer, withdraw

from . import test_page

from .test_page import event, no_scope, organizer, resale_item, ticket  # noqa


def size(item):
    return item.quotas.get().size


def in_cart(client, item):
    client.post(test_page.ADD, test_page.buy(item))
    return CartPosition.objects.filter(item=item).exists()


def order_of(event, ticket, code, testmode):
    order = Order.objects.create(
        code=code, event=event, email='s@example.org', status=Order.STATUS_PAID, testmode=testmode,
        datetime=now(), expires=now() + timedelta(days=10), total=Decimal('19.50'), locale='en',
        sales_channel=event.organizer.sales_channels.get(identifier='web'))
    return OrderPosition.objects.create(order=order, item=ticket, price=Decimal('19.50'))


@pytest.mark.django_db
def test_saving_the_settings_sizes_the_quota(event, ticket, resale_item):
    resale_item.quotas.update(size=5)
    form = ResaleSettingsForm(obj=event, data={
        'enabled': 'on', 'charge': '2.00', 'grace_days': '7', 'tickets_%d' % resale_item.pk: [ticket.pk]})
    assert form.is_valid(), form.errors
    form.save()
    assert size(resale_item) == 0


@pytest.mark.django_db
def test_a_size_set_by_hand_is_put_right_at_once(event, ticket, resale_item, django_capture_on_commit_callbacks):
    test_page.make_offers(event, ticket, 2)
    quota = resale_item.quotas.get()
    quota.size = 50
    with django_capture_on_commit_callbacks(execute=True):
        quota.save()
    assert size(resale_item) == 2


@pytest.mark.django_db
def test_the_periodic_run_puts_a_size_right(client, event, ticket, resale_item):
    # Without a signal, and with no offer at all.
    resale_item.quotas.update(size=5)
    periodic_task.send(None)
    assert size(resale_item) == 0
    assert not in_cart(client, resale_item)


@pytest.mark.django_db
def test_right_sizes_take_no_lock(event, ticket, resale_item, monkeypatch):
    test_page.make_offers(event, ticket, 2)
    monkeypatch.setattr(offers, 'lock_objects', lambda *a, **k: pytest.fail('locked'))
    offers.sync_quotas(event)


@pytest.mark.django_db
def test_a_copied_event_starts_without_places(event, ticket, resale_item):
    test_page.make_offers(event, ticket, 3)
    copy = Event.objects.create(organizer=event.organizer, name='Copy', slug='copy', live=True,
                                plugins=event.plugins, date_from=now() + timedelta(days=60))
    copy.copy_data_from(event)
    assert Quota.objects.get(event=copy, name='Resale').size == 0
    assert Quota.objects.get(event=copy, name='Shop').size == 10
    assert size(resale_item) == 3


def leave_test_mode(client, event, delete):
    user = User.objects.create_user('admin@example.org', 'admin')
    team = Team.objects.create(organizer=event.organizer, all_event_permissions=True, all_events=True)
    team.members.add(user)
    client.force_login(user)
    client.post('/control/event/dummy/dummy/live/', {'testmode': 'false', 'delete': delete})
    client.logout()
    assert not Event.objects.get(pk=event.pk).testmode


@pytest.mark.django_db
@pytest.mark.parametrize('delete', ['yes', ''])
def test_leaving_test_mode_leaves_no_place(client, event, ticket, resale_item, delete,
                                           django_capture_on_commit_callbacks):
    event.testmode = True
    event.save()
    offer(order_of(event, ticket, 'TEST1', testmode=True))
    assert size(resale_item) == 1
    with django_capture_on_commit_callbacks(execute=True):
        leave_test_mode(client, event, delete)
    assert Order.objects.exists() == (not delete)
    assert size(resale_item) == 0
    assert not in_cart(client, resale_item)


@pytest.mark.django_db
def test_real_offers_wait_out_test_mode(event, ticket, resale_item, django_capture_on_commit_callbacks):
    """Test mode switched on for a moment takes no seller's ticket off offer."""
    o = offer(order_of(event, ticket, 'REAL1', testmode=False))
    for testmode, places in ((True, 0), (False, 1)):
        event.testmode = testmode
        with django_capture_on_commit_callbacks(execute=True):
            event.save()
        periodic_task.send(None)
        assert size(resale_item) == places
        assert ResaleOffer.objects.get(pk=o.pk).state == ResaleOffer.STATE_OFFERED


@pytest.mark.django_db
def test_a_quota_shared_with_the_shop_keeps_its_size(event, ticket, resale_item):
    """The settings refuse it, but the organiser can share it afterwards."""
    quota = resale_item.quotas.get()
    quota.items.add(ticket)
    Quota.objects.filter(pk=quota.pk).update(size=300)
    offer(order_of(event, ticket, 'REAL1', testmode=False))
    periodic_task.send(None)
    assert size(resale_item) == 300


@pytest.mark.django_db
def test_one_events_failure_leaves_the_others(event, ticket, resale_item, monkeypatch):
    other = Event.objects.create(organizer=event.organizer, name='First', slug='first', plugins=event.plugins,
                                 date_from=now() - timedelta(days=60))
    other.settings.resale_map = '{"1": 2}'
    resale_item.quotas.update(size=5)
    real = offers.sync_quotas

    def sync(e):
        if e.pk == other.pk:
            raise RuntimeError('broken')
        real(e)

    monkeypatch.setattr(offers, 'sync_quotas', sync)
    offers.sync_all_quotas()
    assert size(resale_item) == 0


@pytest.mark.django_db
def test_an_event_without_the_plugin_keeps_its_sizes(event, ticket, resale_item):
    """The product may be sold as any other by then."""
    event.plugins = 'pretix.plugins.banktransfer'
    event.save()
    resale_item.quotas.update(size=50)
    periodic_task.send(None)
    assert size(resale_item) == 50


@pytest.mark.django_db
def test_a_real_offer_can_be_withdrawn_in_test_mode(event, ticket, resale_item):
    o = offer(order_of(event, ticket, 'REAL1', testmode=False))
    event.testmode = True
    event.save()
    offers.sync_quotas(event)
    withdraw(o)
    assert ResaleOffer.objects.get(pk=o.pk).state == ResaleOffer.STATE_WITHDRAWN
