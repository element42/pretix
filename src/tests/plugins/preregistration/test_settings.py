#
# This file is part of pretix (Community Edition).
#
# Copyright (C) 2014-2020  Raphael Michel and contributors
# Copyright (C) 2020-today pretix GmbH and contributors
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
import re
from datetime import datetime, timezone

import pytest
from bs4 import BeautifulSoup
from django.utils import translation
from django.utils.formats import date_format
from django.utils.timezone import localtime
from django_scopes import scopes_disabled

from pretix.base.models import Team, User
from pretix.plugins.preregistration.settings import SENT

from .conftest import SALE_START

LINKS_AT = datetime(2030, 1, 8, 15, 0, tzinfo=timezone.utc)


@pytest.fixture
def quota(event):
    with scopes_disabled():
        item = event.items.create(name='Regular ticket', default_price=25)
        quota = event.quotas.create(name='Tickets', size=100)
        quota.items.add(item)
    return quota


def url(event):
    return '/control/event/{}/{}/preregistration/'.format(event.organizer.slug, event.slug)


def form_data(quota, **changes):
    data = {
        'preregistration_enabled': 'on',
        'preregistration_links_at_0': '2030-01-08',
        'preregistration_links_at_1': '15:00:00',
        'preregistration_quota': quota.pk,
        'preregistration_uses': '2',
        'preregistration_hours': '24',
        'preregistration_reserve': '10',
        'preregistration_subject_0': 'Your link for {event}',
        'preregistration_text_0': 'Go to {url}, code {code}, {uses} tickets, {hours} hours, {duration}.',
        'preregistration_text_reserved_0': 'Held: {url}, code {code}, {tickets}, {duration}.',
        'preregistration_text_open_0': 'Open: {url}, code {code}, {uses} tickets, {hours} hours, {tickets}, {duration}.',
    }
    data.update(changes)
    return {k: v for k, v in data.items() if v is not None}


def settings_of(event):
    event.settings.flush()
    return event.settings


@pytest.mark.django_db
def test_page_is_in_the_settings_navigation(logged_in_client, event):
    r = logged_in_client.get('/control/event/{}/{}/settings/'.format(event.organizer.slug, event.slug))
    assert r.status_code == 200
    assert 'href="{}"'.format(url(event)) in r.content.decode()


@pytest.mark.django_db
def test_save_valid_settings(logged_in_client, event, quota):
    r = logged_in_client.post(url(event), form_data(quota))
    assert r.status_code == 302
    s = settings_of(event)
    assert s.preregistration_enabled
    assert s.preregistration_links_at == LINKS_AT
    assert s.preregistration_quota == quota.pk
    assert (s.preregistration_uses, s.preregistration_hours, s.preregistration_reserve) == (2, 24, 10)
    assert s.preregistration_subject.localize('en') == 'Your link for {event}'


def assert_refused(r, event, message):
    """The page comes back with the message in its error block, and nothing is stored."""
    assert r.status_code == 200
    content = r.content.decode()
    errors = re.findall(r'<div class="alert alert-danger">.*?</div>|<div class="help-block">.*?</div>', content, re.S)
    assert any(message in e for e in errors), message
    assert not settings_of(event).preregistration_enabled


@pytest.mark.django_db
def test_refuses_enabled_without_sale_start(logged_in_client, event, quota):
    event.presale_start = None
    event.save()
    r = logged_in_client.post(url(event), form_data(quota))
    assert_refused(r, event, "Preregistration needs the event&#x27;s sale start")


@pytest.mark.django_db
def test_refuses_enabled_without_link_time(logged_in_client, event, quota):
    r = logged_in_client.post(url(event), form_data(quota, preregistration_links_at_0=None, preregistration_links_at_1=None))
    assert_refused(r, event, 'Preregistration needs a link time.')


@pytest.mark.django_db
@pytest.mark.parametrize('day,time', [('2030-01-10', '15:00:00'), ('2030-01-11', '09:00:00')])
def test_refuses_link_time_not_before_sale_start(logged_in_client, event, quota, day, time):
    r = logged_in_client.post(url(event), form_data(quota, preregistration_links_at_0=day, preregistration_links_at_1=time))
    assert_refused(r, event, 'The link time must lie before the sale start.')


@pytest.mark.django_db
def test_refuses_quota_of_another_event(logged_in_client, event, other_event, quota):
    with scopes_disabled():
        foreign = other_event.quotas.create(name='Theirs', size=10)
    r = logged_in_client.post(url(event), form_data(quota, preregistration_quota=foreign.pk))
    assert_refused(r, event, 'Select a valid choice.')
    assert settings_of(event).preregistration_quota is None


@pytest.mark.django_db
def test_refuses_event_with_subevents(logged_in_client, event, quota):
    event.has_subevents = True
    event.save()
    r = logged_in_client.post(url(event), form_data(quota))
    assert_refused(r, event, 'An event with dates (an event series) cannot use preregistration.')


@pytest.mark.django_db
def test_refuses_enabled_without_quota(logged_in_client, event, quota):
    r = logged_in_client.post(url(event), form_data(quota, preregistration_quota=''))
    assert_refused(r, event, 'Preregistration needs a quota.')


@pytest.mark.django_db
def test_saves_disabled_without_sale_start_link_time_or_quota(logged_in_client, event, quota):
    event.presale_start = None
    event.save()
    r = logged_in_client.post(url(event), form_data(
        quota, preregistration_enabled=None, preregistration_links_at_0=None, preregistration_links_at_1=None,
        preregistration_quota='', preregistration_uses='3',
    ))
    assert r.status_code == 302
    assert settings_of(event).preregistration_uses == 3


@pytest.mark.django_db
@pytest.mark.parametrize('field,value,message', [
    ('preregistration_text_0', 'Go to {urll}', 'Invalid placeholder: {urll}'),
    ('preregistration_text_reserved_0', 'Held: {url} {code', 'There is an error with your placeholder syntax.'),
    ('preregistration_subject_0', 'Your link: {url}', 'Invalid placeholder: {url}'),
    ('preregistration_text_0', 'Use code {code} in the shop.', 'The text must hold the link: {url}.'),
    ('preregistration_text_open_0', 'Open: code {code}.', 'The text must hold the link: {url}.'),
    ('preregistration_text_reserved_0', 'Held for you: code {code}.', 'The text must hold the link: {url}.'),
])
def test_refuses_texts_with_wrong_placeholders(logged_in_client, event, quota, field, value, message):
    r = logged_in_client.post(url(event), form_data(quota, **{field: value}))
    assert_refused(r, event, message)


@pytest.mark.django_db
def test_page_and_menu_need_the_settings_permission(client, event):
    user = User.objects.create_user('orders@example.org', 'orders')
    team = Team.objects.create(organizer=event.organizer, limit_event_permissions={'event.orders:read': True})
    team.members.add(user)
    team.limit_events.add(event)
    client.force_login(user)
    assert client.get(url(event)).status_code == 403
    r = client.get('/control/event/{}/{}/'.format(event.organizer.slug, event.slug))
    assert r.status_code == 200
    # The menu holds the sign-ups (under the same path), not the settings.
    assert 'href="{}"'.format(url(event)) not in r.content.decode()


@pytest.mark.django_db
def test_page_says_when_the_sale_start_is_not_set(logged_in_client, event):
    event.presale_start = None
    event.save()
    content = logged_in_client.get(url(event)).content.decode()
    assert 'not set' in content.split('Public sale start', 1)[1].split('</dd>', 1)[0]


@pytest.mark.django_db
def test_link_time_is_locked_once_links_are_out(logged_in_client, event, quota):
    event.settings.preregistration_links_at = LINKS_AT
    event.log_action(SENT, data={'count': 3})
    r = logged_in_client.get(url(event))
    tag = re.search(r'<input[^>]*name="preregistration_links_at_0"[^>]*>', r.content.decode())
    assert tag and ' disabled' in tag.group(0)
    r = logged_in_client.post(url(event), form_data(quota, preregistration_links_at_0='2030-01-09'))
    assert r.status_code == 302
    assert settings_of(event).preregistration_links_at == LINKS_AT


@pytest.mark.django_db
def test_page_shows_sale_start_and_quota_products(logged_in_client, event, quota):
    event.settings.preregistration_quota = quota.pk
    r = logged_in_client.get(url(event))
    content = r.content.decode()
    assert 'Regular ticket' in content
    with translation.override('en'):
        assert date_format(localtime(SALE_START, event.timezone), 'SHORT_DATETIME_FORMAT') in content


@pytest.mark.django_db
@pytest.mark.parametrize('day,time,instant', [
    # Winter time: UTC+1.
    ('2030-01-08', '15:00:00', datetime(2030, 1, 8, 14, 0, tzinfo=timezone.utc)),
    # The night of the March change (31 March 2030, 02:00 becomes 03:00): before and after.
    ('2030-03-31', '01:30:00', datetime(2030, 3, 31, 0, 30, tzinfo=timezone.utc)),
    ('2030-03-31', '03:30:00', datetime(2030, 3, 31, 1, 30, tzinfo=timezone.utc)),
])
def test_link_time_is_the_events_local_time(logged_in_client, event, quota, day, time, instant):
    event.settings.timezone = 'Europe/Amsterdam'
    event.presale_start = datetime(2030, 4, 1, 15, 0, tzinfo=timezone.utc)
    event.save()
    r = logged_in_client.post(url(event), form_data(
        quota, preregistration_links_at_0=day, preregistration_links_at_1=time))
    assert r.status_code == 302
    assert settings_of(event).preregistration_links_at == instant
    # The page shows it back as entered.
    doc = BeautifulSoup(logged_in_client.get(url(event)).content.decode(), 'lxml')
    shown = (doc.select_one('input[name="preregistration_links_at_0"]')['value'],
             doc.select_one('input[name="preregistration_links_at_1"]')['value'])
    assert shown == (day, time)
