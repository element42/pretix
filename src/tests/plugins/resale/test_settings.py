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
from html import unescape

import pytest
from django.utils.timezone import now
from django.utils.translation import override
from django_scopes import scopes_disabled

from pretix.base.models import (
    CartPosition, Event, Order, OrderPosition, Organizer, Team, User,
)
from pretix.base.settings import DEFAULTS
from pretix.plugins.resale.channels import ensure_channel
from pretix.plugins.resale.models import ResaleOffer
from pretix.plugins.resale.views import warnings

PLUGIN = 'pretix.plugins.resale'
SALE_START = datetime(2030, 1, 10, 15, 0, tzinfo=timezone.utc)
EVENT_DATE = datetime(2030, 2, 1, 20, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def no_scope():
    with scopes_disabled():
        yield


@pytest.fixture
def organizer():
    return Organizer.objects.create(name='Dummy', slug='dummy')


@pytest.fixture
def event(organizer):
    event = Event.objects.create(
        organizer=organizer, name='Dummy', slug='dummy', date_from=EVENT_DATE, live=True,
        presale_start=SALE_START, plugins=PLUGIN,
    )
    ensure_channel(organizer)
    event.settings.set('payment_manual__enabled', True)
    event.settings.set('payment_manual__restrict_to_sales_channels', ['web', 'resale'])
    return event


@pytest.fixture
def logged_in_client(client, event):
    user = User.objects.create_user('admin@example.org', 'admin')
    team = Team.objects.create(organizer=event.organizer, all_event_permissions=True)
    team.members.add(user)
    team.limit_events.add(event)
    client.force_login(user)
    return client


@pytest.fixture
def items(event):
    """Two tickets, and two resale products, each with a quota of its own."""
    with scopes_disabled():
        channel = event.organizer.sales_channels.get(identifier='resale')
        result = {}
        for name in ('Early', 'Late'):
            result[name] = event.items.create(name=name, default_price=Decimal('25.00'), admission=True)
            product = event.items.create(name='Resale ' + name, default_price=Decimal('25.00'), admission=True,
                                         all_sales_channels=False)
            product.limit_sales_channels.add(channel)
            quota = event.quotas.create(name='Resale ' + name, size=0)
            quota.items.add(product)
            result['Resale ' + name] = product
    return result


def url(event):
    return '/control/event/{}/{}/resale/'.format(event.organizer.slug, event.slug)


def form_data(items, **changes):
    data = {
        'enabled': 'on',
        'tickets_{}'.format(items['Resale Early'].pk): [items['Early'].pk],
        'tickets_{}'.format(items['Resale Late'].pk): [items['Late'].pk],
        'charge': '2.00',
        'grace_days': '7',
    }
    data.update(changes)
    return {k: v for k, v in data.items() if v is not None}


def settings_of(event):
    event.settings.flush()
    return event.settings


def assert_refused(r, event, message):
    """The page comes back with the message in its error block, and nothing
    is stored."""
    assert r.status_code == 200
    assert message in r.content.decode().replace('&#x27;', "'"), message
    s = settings_of(event)
    assert not s.resale_enabled
    assert s.resale_map == '{}'


@pytest.mark.django_db
def test_page_needs_settings_permission(client, event, items):
    user = User.objects.create_user('reader@example.org', 'reader')
    # Every event permission but the settings one.
    team = Team.objects.create(organizer=event.organizer, limit_event_permissions={
        'event.orders:read': True, 'event.orders:write': True, 'event.settings.payment:write': True,
        'event.items:write': True,
    })
    team.members.add(user)
    team.limit_events.add(event)
    client.force_login(user)
    assert client.get(url(event)).status_code == 403
    assert client.post(url(event), form_data(items)).status_code == 403
    assert not settings_of(event).resale_enabled


@pytest.mark.django_db
def test_page_is_in_the_settings_navigation(logged_in_client, event, items):
    r = logged_in_client.get('/control/event/{}/{}/settings/'.format(event.organizer.slug, event.slug))
    assert 'href="{}"'.format(url(event)) in r.content.decode()
    assert logged_in_client.get(url(event)).status_code == 200


@pytest.mark.django_db
def test_saves_the_map(logged_in_client, event, items):
    r = logged_in_client.post(url(event), form_data(
        items, starts_0='2030-01-12', starts_1='10:00:00', ends_0='2030-02-01', ends_1='18:00:00',
        charge='3.50', grace_days='5',
    ))
    assert r.status_code == 302
    s = settings_of(event)
    assert s.resale_enabled
    assert json.loads(s.resale_map) == {
        str(items['Early'].pk): items['Resale Early'].pk, str(items['Late'].pk): items['Resale Late'].pk,
    }
    assert s.resale_starts == datetime(2030, 1, 12, 10, 0, tzinfo=timezone.utc)
    assert s.resale_ends == datetime(2030, 2, 1, 18, 0, tzinfo=timezone.utc)
    assert s.resale_charge == Decimal('3.50')
    assert s.resale_grace_days == 5
    # The page shows what was saved.
    page = logged_in_client.get(url(event)).content.decode()
    assert 'value="3.50"' in page


@pytest.mark.django_db
def test_turning_resale_on_adds_the_channel_to_the_emails(logged_in_client, event, items):
    logged_in_client.post(url(event), form_data(items))
    s = settings_of(event)
    assert s.resale_enabled
    assert s.mail_sales_channel_placed_paid.count('resale') == 1
    logged_in_client.post(url(event), form_data(items, enabled=None))
    assert not settings_of(event).resale_enabled
    logged_in_client.post(url(event), form_data(items))
    assert settings_of(event).mail_sales_channel_placed_paid.count('resale') == 1


@pytest.mark.django_db
def test_refuses_a_product_sold_elsewhere(logged_in_client, event, items):
    with scopes_disabled():
        items['Resale Early'].limit_sales_channels.add(event.organizer.sales_channels.get(identifier='web'))
    r = logged_in_client.post(url(event), form_data(items))
    assert_refused(r, event, 'Resale Early must be sold only in the resale channel.')


@pytest.mark.django_db
def test_refuses_a_product_without_a_quota_of_its_own(logged_in_client, event, items):
    with scopes_disabled():
        event.quotas.get(name='Resale Early').items.add(items['Early'])
    r = logged_in_client.post(url(event), form_data(items))
    assert_refused(r, event, 'Resale Early needs a quota of its own, used by no other product.')


@pytest.mark.django_db
def test_refuses_a_product_without_any_quota(logged_in_client, event, items):
    with scopes_disabled():
        event.quotas.get(name='Resale Late').delete()
    r = logged_in_client.post(url(event), form_data(items))
    assert_refused(r, event, 'Resale Late needs a quota of its own, used by no other product.')


@pytest.mark.django_db
def test_refuses_a_ticket_taken_twice(logged_in_client, event, items):
    r = logged_in_client.post(url(event), form_data(
        items, **{'tickets_{}'.format(items['Resale Late'].pk): [items['Early'].pk, items['Late'].pk]}))
    assert_refused(r, event, 'Early is taken by two resale products.')


@pytest.mark.django_db
def test_refuses_a_window_that_does_not_end_after_it_starts(logged_in_client, event, items):
    r = logged_in_client.post(url(event), form_data(
        items, starts_0='2030-01-12', starts_1='10:00:00', ends_0='2030-01-12', ends_1='10:00:00'))
    assert_refused(r, event, 'The resale window must end after it starts.')


@pytest.mark.django_db
def test_an_empty_window_field_means_the_events_default(logged_in_client, event, items):
    # The default window is from the sale start (Jan 10) to the event (Feb 1).
    event.settings.resale_starts = datetime(2030, 3, 1, tzinfo=timezone.utc)
    r = logged_in_client.post(url(event), form_data(items, ends_0='2030-01-20', ends_1='10:00:00'))
    assert r.status_code == 302
    s = settings_of(event)
    assert s.resale_starts is None
    assert s.resale_ends == datetime(2030, 1, 20, 10, 0, tzinfo=timezone.utc)


@pytest.mark.django_db
def test_an_empty_window_field_is_not_checked_against_the_saved_value(logged_in_client, event, items):
    event.settings.resale_starts = datetime(2029, 12, 1, tzinfo=timezone.utc)
    r = logged_in_client.post(url(event), form_data(items, ends_0='2030-01-05', ends_1='10:00:00'))
    assert_refused(r, event, 'The resale window must end after it starts.')


@pytest.mark.django_db
def test_an_empty_end_means_the_events_end(logged_in_client, event, items):
    event.settings.resale_ends = datetime(2030, 1, 5, tzinfo=timezone.utc)
    r = logged_in_client.post(url(event), form_data(items, starts_0='2030-01-20', starts_1='10:00:00'))
    assert r.status_code == 302
    assert settings_of(event).resale_ends is None


@pytest.mark.django_db
def test_refuses_resale_without_a_payment_method_in_the_channel(logged_in_client, event, items):
    event.settings.set('payment_manual__restrict_to_sales_channels', ['web'])
    r = logged_in_client.post(url(event), form_data(items))
    assert_refused(r, event, 'No active payment method is offered in the resale channel. Allow the resale '
                             'channel in a payment method')
    # Left off, the map saves.
    r = logged_in_client.post(url(event), form_data(items, enabled=None))
    assert r.status_code == 302


@pytest.mark.django_db
def test_the_free_provider_is_no_payment_method(logged_in_client, event, items):
    event.settings.set('payment_manual__restrict_to_sales_channels', ['web'])
    event.settings.set('payment_free__restrict_to_sales_channels', ['web', 'resale'])
    r = logged_in_client.post(url(event), form_data(items))
    assert_refused(r, event, 'No active payment method is offered in the resale channel.')


@pytest.mark.django_db
def test_refuses_resale_in_an_event_not_sold_in_the_channel(logged_in_client, event, items):
    with scopes_disabled():
        event.all_sales_channels = False
        event.save()
        event.limit_sales_channels.set([event.organizer.sales_channels.get(identifier='web')])
    r = logged_in_client.post(url(event), form_data(items))
    assert_refused(r, event, 'The event is not sold in the resale channel.')


def _in_use(event, items, use):
    """The mapped product "Resale Early" with an open offer, an unpaid
    resale order or a live cart holding it."""
    product = items['Resale Early']

    def order(status, item, channel):
        o = Order.objects.create(
            code='USE1', event=event, email='a@example.org', status=status, datetime=now(),
            expires=now() + timedelta(days=1), total=Decimal('25.00'), locale='en',
            sales_channel=event.organizer.sales_channels.get(identifier=channel),
        )
        return OrderPosition.objects.create(order=o, item=item, price=Decimal('25.00'))

    if use == 'offer':
        ResaleOffer.objects.create(event=event, position=order('p', items['Early'], 'web'), resale_item=product,
                                   item=items['Early'], price=Decimal('25.00'), refund_amount=Decimal('23.00'))
    elif use == 'order':
        order('n', product, 'resale')
    else:
        CartPosition.objects.create(event=event, cart_id='a', item=product, price=Decimal('25.00'),
                                    expires=now() + timedelta(minutes=10 if use == 'cart' else -10))


@pytest.mark.django_db
@pytest.mark.parametrize('use', ['offer', 'order', 'cart'])
@pytest.mark.parametrize('left_the_channel', [False, True])
def test_refuses_to_unmap_a_product_in_use(logged_in_client, event, items, use, left_the_channel):
    _enabled(event, items)
    _in_use(event, items, use)
    saved = settings_of(event).resale_map
    data = form_data(items)
    if left_the_channel:
        items['Resale Early'].limit_sales_channels.clear()
    else:
        del data['tickets_{}'.format(items['Resale Early'].pk)]
    r = logged_in_client.post(url(event), data)
    assert r.status_code == 200
    assert 'Resale Early cannot be taken out of resale now' in r.content.decode()
    assert settings_of(event).resale_map == saved


@pytest.mark.django_db
def test_unmaps_a_product_only_an_expired_cart_holds(logged_in_client, event, items):
    _enabled(event, items)
    _in_use(event, items, 'expired cart')
    data = form_data(items)
    del data['tickets_{}'.format(items['Resale Early'].pk)]
    assert logged_in_client.post(url(event), data).status_code == 302
    assert json.loads(settings_of(event).resale_map) == {str(items['Late'].pk): items['Resale Late'].pk}


def _enabled(event, items):
    event.settings.resale_enabled = True
    event.settings.resale_map = json.dumps({str(items['Early'].pk): items['Resale Early'].pk})


@pytest.mark.django_db
def test_warns_without_the_placeholder(logged_in_client, event, items):
    _enabled(event, items)
    message = 'The order placed and order paid emails do not contain {resale_note}.'
    assert message in logged_in_client.get(url(event)).content.decode()
    for key in ('mail_text_order_placed', 'mail_text_order_paid'):
        event.settings.set(key, 'Hello {resale_note}')
    assert message not in logged_in_client.get(url(event)).content.decode()
    event.settings.set('mail_text_order_paid', 'Hello')
    assert message in logged_in_client.get(url(event)).content.decode()


@pytest.mark.django_db
def test_warns_on_a_payment_term_in_days(logged_in_client, event, items):
    _enabled(event, items)
    message = 'Unpaid resale orders hold a ticket until they expire. Set the payment term in minutes ' \
              'and turn on automatic expiry.'
    assert message in logged_in_client.get(url(event)).content.decode()
    event.settings.payment_term_mode = 'minutes'
    event.settings.payment_term_expire_automatically = False
    assert message in logged_in_client.get(url(event)).content.decode()
    event.settings.payment_term_expire_automatically = True
    assert message not in logged_in_client.get(url(event)).content.decode()


@pytest.mark.django_db
def test_warns_on_an_expiration_delay(logged_in_client, event, items):
    _enabled(event, items)
    event.settings.payment_term_mode = 'minutes'
    event.settings.payment_term_expire_automatically = True
    message = 'Unpaid resale orders hold a ticket for days longer: set "Expiration delay" to 0.'
    assert message not in unescape(logged_in_client.get(url(event)).content.decode())
    event.settings.payment_term_expire_delay_days = 2
    assert message in unescape(logged_in_client.get(url(event)).content.decode())


@pytest.mark.django_db
@pytest.mark.parametrize('lang,earlier', [
    ('nl', 'valt eerder'), ('nl-informal', 'valt eerder'), ('de', 'liegt früher'), ('de-informal', 'liegt früher'),
])
def test_warnings_name_the_fields_as_the_settings_do(event, items, lang, earlier):
    """The labels pretix's settings show in the same language."""
    _enabled(event, items)
    event.settings.payment_term_expire_delay_days = 2
    event.presale_end = EVENT_DATE - timedelta(hours=1)
    labels = [DEFAULTS[key]['form_kwargs']['label'] for key in ('payment_term_expire_delay_days', 'payment_term_last')]
    with override(lang):
        texts = warnings(event)
        delay, last = [str(label) for label in labels]
        sale_end = str(Event._meta.get_field('presale_end').verbose_name)
    assert [t for t in texts if delay in t and t.rstrip('.').endswith('0')]
    assert [t for t in texts if sale_end in t and last in t and earlier in t]


@pytest.mark.django_db
def test_warns_when_the_shops_sale_ends_before_resale(logged_in_client, event, items):
    """The resale window ends with the event, at 2030-02-01 20:00."""
    _enabled(event, items)
    message = 'Resale closes before its window ends'

    def warned():
        settings_of(event)
        return message in logged_in_client.get(url(event)).content.decode()

    assert not warned()
    event.presale_end = EVENT_DATE - timedelta(hours=1)
    event.save()
    assert warned()
    event.settings.resale_ends = EVENT_DATE - timedelta(hours=2)
    assert not warned()
    event.presale_end = None
    event.save()
    event.settings.payment_term_last = '2030-01-31'
    assert warned()
    event.settings.payment_term_last = '2030-02-01'
    assert not warned()


@pytest.mark.django_db
def test_warns_on_a_checkin_list_without_the_resale_product(logged_in_client, event, items):
    _enabled(event, items)
    with scopes_disabled():
        listing = event.checkin_lists.create(name='Door', all_products=False)
        listing.limit_products.add(items['Early'])
        both = event.checkin_lists.create(name='Both', all_products=False)
        both.limit_products.add(items['Early'], items['Resale Early'])
        event.checkin_lists.create(name='Everything', all_products=True)
        other = event.checkin_lists.create(name='Late only', all_products=False)
        other.limit_products.add(items['Late'])
    page = logged_in_client.get(url(event)).content.decode()
    assert 'Check-in list Door does not include Resale Early.' in page
    assert 'Check-in list Both' not in page
    assert 'Check-in list Everything' not in page
    # The map holds no entry for Late.
    assert 'Check-in list Late only' not in page


def copy(event, organizer=None, slug='copy'):
    with scopes_disabled():
        new = Event.objects.create(organizer=organizer or event.organizer, name='Copy', slug=slug,
                                   date_from=EVENT_DATE)
        new.copy_data_from(event)
        return Event.objects.get(pk=new.pk)


@pytest.mark.django_db
def test_copy_maps_items_and_turns_resale_off(event, items):
    _enabled(event, items)
    event.settings.resale_map = json.dumps({
        str(items['Early'].pk): items['Resale Early'].pk, str(items['Late'].pk): items['Resale Late'].pk,
    })
    event.settings.resale_charge = Decimal('3.00')
    new = copy(event)
    with scopes_disabled():
        early, late = new.items.get(name='Early'), new.items.get(name='Late')
        resale_early, resale_late = new.items.get(name='Resale Early'), new.items.get(name='Resale Late')
    assert json.loads(new.settings.resale_map) == {
        str(early.pk): resale_early.pk, str(late.pk): resale_late.pk,
    }
    assert early.pk != items['Early'].pk
    assert new.settings.resale_enabled is False
    assert new.settings.resale_charge == Decimal('3.00')
    assert event.settings.resale_enabled


@pytest.mark.django_db
def test_copy_drops_entries_whose_items_were_not_copied(event, items):
    event.settings.resale_map = json.dumps({
        str(items['Early'].pk): items['Resale Early'].pk, str(items['Late'].pk): items['Resale Late'].pk,
    })
    with scopes_disabled():
        items['Late'].delete()
        new = copy(event)
        resale_early = new.items.get(name='Resale Early')
        early = new.items.get(name='Early')
    assert json.loads(new.settings.resale_map) == {str(early.pk): resale_early.pk}


@pytest.mark.django_db
def test_copy_maps_the_tax_rule(event, items):
    with scopes_disabled():
        rule = event.tax_rules.create(name='Fee', rate=Decimal('9.00'))
    event.settings.resale_charge_tax_rule = rule.pk
    new = copy(event)
    with scopes_disabled():
        new_rule = new.tax_rules.get(name='Fee')
    assert new_rule.pk != rule.pk
    assert new.settings.resale_charge_tax_rule == new_rule.pk


@pytest.mark.django_db
def test_copy_without_a_tax_rule_has_none(event, items):
    new = copy(event)
    assert new.settings.resale_charge_tax_rule is None


@pytest.mark.django_db
def test_copy_into_another_organiser_has_the_channel(event, items):
    event.settings.resale_starts = datetime(2030, 1, 12, tzinfo=timezone.utc)
    event.settings.resale_ends = datetime(2030, 1, 30, tzinfo=timezone.utc)
    event.settings.resale_map = json.dumps({str(items['Early'].pk): items['Resale Early'].pk})
    other = Organizer.objects.create(name='Other', slug='other')
    assert not other.sales_channels.filter(identifier='resale').exists()
    new = copy(event, organizer=other)
    assert other.sales_channels.filter(identifier='resale').count() == 1
    assert new.settings.resale_enabled is False
    channel = other.sales_channels.get(identifier='resale')
    resale = new.items.get(name='Resale Early')
    assert resale.all_sales_channels is False
    assert list(resale.limit_sales_channels.all()) == [channel]
    assert new.settings.resale_starts is None
    assert new.settings.resale_ends is None


@pytest.mark.django_db
def test_the_log_holds_the_map_change(logged_in_client, event, items):
    logged_in_client.post(url(event), form_data(items))
    entry = event.logentry_set.filter(action_type='pretix.event.settings').latest('pk')
    assert json.loads(entry.data)['resale_map'] == {
        str(items['Early'].pk): items['Resale Early'].pk, str(items['Late'].pk): items['Resale Late'].pk,
    }
