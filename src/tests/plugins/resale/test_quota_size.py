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
import json
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core import mail as djmail
from django.db import transaction
from django.utils.timezone import now

from pretix.base.models import (
    CartPosition, Event, Order, OrderPosition, Organizer, Quota, Team, User,
)
from pretix.base.services.locking import LockTimeoutException
from pretix.base.services.orders import OrderError, cancel_order
from pretix.base.signals import periodic_task
from pretix.plugins.resale.forms import ResaleSettingsForm
from pretix.plugins.resale.models import ResaleAlert, ResaleOffer
from pretix.plugins.resale.services import offers
from pretix.plugins.resale.services.offers import offer, withdraw
from pretix.plugins.resale.settings import resale_map
from pretix.plugins.resale.views import warnings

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
def test_a_quota_shared_with_the_shop_keeps_its_size(client, event, ticket, resale_item):
    """The settings refuse it, but the organiser can share it afterwards."""
    quota = resale_item.quotas.get()
    quota.items.add(ticket)
    Quota.objects.filter(pk=quota.pk).update(size=300)
    offer(order_of(event, ticket, 'REAL1', testmode=False))
    periodic_task.send(None)
    assert size(resale_item) == 300
    # Its places are the shop's, not offers: the page sells none, and the settings say why.
    assert not in_cart(client, resale_item)
    event.settings.resale_enabled = True
    assert 'Beats only (resale) needs a quota of its own, used by no other product.' in warnings(event)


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


def waiting_buyer(event, item, testmode):
    position = order_of(event, item, 'BUY1', testmode)
    Order.objects.filter(pk=position.order_id).update(
        status=Order.STATUS_PENDING, sales_channel=event.organizer.sales_channels.get(identifier='resale'))
    return position


@pytest.mark.django_db
def test_an_unpaid_test_order_takes_no_place_from_a_real_offer(client, event, ticket, resale_item):
    waiting_buyer(event, resale_item, testmode=True)
    o = offer(order_of(event, ticket, 'REAL1', testmode=False))
    assert offers.free_count(resale_item) == 1
    withdraw(o)
    assert offers.free_count(resale_item) == 0
    offer(OrderPosition.objects.get(pk=o.position_id))
    assert in_cart(client, resale_item)


@pytest.mark.django_db
def test_a_real_offer_a_buyer_waits_for_stays_in_test_mode(event, ticket, resale_item):
    o = offer(order_of(event, ticket, 'REAL1', testmode=False))
    waiting_buyer(event, resale_item, testmode=False)
    event.testmode = True
    event.save()
    offers.sync_quotas(event)
    with pytest.raises(OrderError):
        withdraw(o)
    Order.objects.filter(code='BUY1').update(status=Order.STATUS_EXPIRED)
    withdraw(o)


@pytest.mark.django_db
def test_deleting_one_test_order_takes_its_place(event, ticket, resale_item, django_capture_on_commit_callbacks):
    event.testmode = True
    event.save()
    position = order_of(event, ticket, 'TEST1', testmode=True)
    offer(position)
    offer(order_of(event, ticket, 'TEST2', testmode=True))
    with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
        position.order.gracefully_delete()
    assert size(resale_item) == 1


@pytest.mark.django_db
def test_a_busy_quota_does_not_fail_the_settings(event, ticket, resale_item, monkeypatch):
    def busy(*args, **kwargs):
        raise LockTimeoutException()

    resale_item.quotas.update(size=5)
    form = ResaleSettingsForm(obj=event, data={
        'enabled': 'on', 'charge': '3.00', 'grace_days': '9', 'tickets_%d' % resale_item.pk: [ticket.pk]})
    assert form.is_valid(), form.errors
    monkeypatch.setattr(offers, 'lock_objects', busy)
    form.save()
    assert (event.settings.resale_charge, event.settings.resale_grace_days) == (Decimal('3.00'), 9)


@pytest.mark.django_db
def test_a_copy_to_another_organiser_starts_without_places(event, ticket, resale_item):
    test_page.make_offers(event, ticket, 3)
    other = Organizer.objects.create(name='Other', slug='other')
    copy = Event.objects.create(organizer=other, name='Copy', slug='copy', plugins=event.plugins,
                                date_from=now() + timedelta(days=60))
    copy.copy_data_from(event)
    assert Quota.objects.get(event=copy, name='Resale').size == 0
    assert size(resale_item) == 3


@pytest.mark.django_db
def test_a_copy_made_without_the_plugin_starts_afresh_with_it(event, ticket, resale_item):
    """The settings were copied as they are, with the source's products."""
    event.plugins = 'pretix.plugins.banktransfer'
    event.save()
    copy = Event.objects.create(organizer=event.organizer, name='Copy', slug='copy', plugins=event.plugins,
                                date_from=now() + timedelta(days=60))
    copy.copy_data_from(event)
    assert copy.settings.resale_enabled
    copy.enable_plugin('pretix.plugins.resale')
    copy.save()
    copy = Event.objects.get(pk=copy.pk)
    assert not copy.settings.resale_enabled and resale_map(copy) == {}
    # The source, ticked again, keeps its settings.
    event.enable_plugin('pretix.plugins.resale')
    event.save()
    assert event.settings.resale_enabled and resale_map(event)


@pytest.mark.django_db
@pytest.mark.parametrize('channels', ['all', 'web too'])
def test_a_product_taken_back_into_the_shop_keeps_its_size(client, event, ticket, resale_item, channels):
    """The map is still saved, and the plugin on."""
    if channels == 'all':
        resale_item.all_sales_channels = True
        resale_item.save()
    else:
        resale_item.limit_sales_channels.add(event.organizer.sales_channels.get(identifier='web'))
    resale_item.quotas.update(size=50)
    periodic_task.send(None)
    assert size(resale_item) == 50
    order = order_of(event, resale_item, 'SHOP1', testmode=False).order
    cancel_order(order.pk, send_mail=False)
    assert size(resale_item) == 50
    # Nor does the resale page sell the shop's places, and the settings say why.
    assert offers.free_count(resale_item) == 0
    assert not in_cart(client, resale_item)
    event.settings.resale_enabled = True
    assert 'Beats only (resale) must be sold only in the resale channel.' in warnings(event)


@pytest.mark.django_db
def test_deleting_a_test_buyer_takes_their_place(event, ticket, resale_item, django_capture_on_commit_callbacks):
    event.testmode = True
    event.save()
    o = offer(order_of(event, ticket, 'TEST1', testmode=True))
    buyer = order_of(event, resale_item, 'BUY1', testmode=True)
    ResaleOffer.objects.filter(pk=o.pk).update(state=ResaleOffer.STATE_SOLD, buyer_position=buyer)
    with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
        buyer.order.gracefully_delete()
    assert size(resale_item) == 0


@pytest.mark.django_db
def test_ticking_the_plugin_again_keeps_the_settings_after_a_product_is_deleted(event, ticket, resale_item):
    gone = event.items.create(name='Gone', default_price=Decimal('19.50'))
    event.settings.resale_map = json.dumps({str(ticket.pk): resale_item.pk, str(gone.pk): resale_item.pk})
    gone.delete()
    event.plugins = 'pretix.plugins.banktransfer'
    event.enable_plugin('pretix.plugins.resale')
    event.save()
    assert event.settings.resale_enabled
    assert resale_map(event)[ticket.pk] == resale_item.pk


@pytest.mark.django_db
def test_an_offer_can_be_withdrawn_while_a_shared_quota_is_sold_out(event, ticket, resale_item):
    o = offer(order_of(event, ticket, 'REAL1', testmode=False))
    quota = resale_item.quotas.get()
    quota.items.add(ticket)
    Quota.objects.filter(pk=quota.pk).update(size=0)
    buyer = waiting_buyer(event, resale_item, testmode=False)
    with pytest.raises(OrderError):
        withdraw(o)
    Order.objects.filter(pk=buyer.order_id).update(status=Order.STATUS_EXPIRED)
    withdraw(o)
    assert ResaleOffer.objects.get(pk=o.pk).state == ResaleOffer.STATE_WITHDRAWN


@pytest.mark.django_db
def test_no_alert_for_a_ticket_the_page_does_not_sell(event, ticket, resale_item):
    ResaleAlert.objects.create(event=event, email='ann@example.org', locale='en').items.add(resale_item)
    o = offer(order_of(event, ticket, 'REAL1', testmode=False))
    args = (event.pk, resale_item.pk, o.position.order_id, o.position_id)
    resale_item.quotas.get().items.add(ticket)
    djmail.outbox = []
    offers.notify_alerts.apply(args=args, throw=True)
    assert djmail.outbox == []
    resale_item.quotas.get().items.remove(ticket)
    offers.notify_alerts.apply(args=args, throw=True)
    assert [m.to for m in djmail.outbox] == [['ann@example.org']]


@pytest.mark.django_db
def test_a_size_still_to_be_put_right_sells_no_more_than_the_offers(client, event, ticket, resale_item):
    """A product limited to the resale channel again: saving it sizes nothing."""
    resale_item.quotas.update(size=50)
    assert offers.free_count(resale_item) == 0
    assert not in_cart(client, resale_item)
    test_page.make_offers(event, ticket, 2)
    resale_item.quotas.update(size=50)
    assert offers.free_count(resale_item) == 2


@pytest.mark.django_db
def test_a_shop_order_keeps_no_offer_from_being_withdrawn(event, ticket, resale_item):
    o = offer(order_of(event, ticket, 'REAL1', testmode=False))
    resale_item.all_sales_channels = True
    resale_item.save()
    order_of(event, resale_item, 'SHOP1', testmode=False)
    withdraw(o)
    assert ResaleOffer.objects.get(pk=o.pk).state == ResaleOffer.STATE_WITHDRAWN
