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
from datetime import datetime, timedelta, timezone

import pytest
from django.contrib.messages import get_messages
from django.test import Client
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.plugins.preregistration import views
from pretix.plugins.preregistration.models import Preregistration
from pretix.plugins.preregistration.settings import phase

from .conftest import SALE_START

CONFIRMED = "You are signed up. We will email you a personal link before the public sale."
CLOSED = "Signing up has closed."
LINKS_AT = datetime(2030, 1, 8, 15, 0, tzinfo=timezone.utc)


@pytest.fixture
def open_event(event):
    event.settings.preregistration_enabled = True
    event.settings.preregistration_links_at = LINKS_AT
    return event


def url(event):
    return '/{}/{}/preregistration/'.format(event.organizer.slug, event.slug)


def messages_of(r):
    return [str(m) for m in get_messages(r.wsgi_request)]


def sign_up(client, event, data):
    """Posts the sign-up and opens the page it goes back to, as a browser does, which
    shows and so clears the message."""
    r = client.post(url(event), data)
    shown = messages_of(r)
    if r.status_code == 302:
        client.get(r['Location'])
    return r, shown


def signups(event):
    with scopes_disabled():
        return list(Preregistration.objects.filter(event=event))


def assert_confirmed(r, event):
    assert r.status_code == 302
    assert r['Location'] == '/{}/{}/'.format(event.organizer.slug, event.slug)
    assert messages_of(r) == [CONFIRMED]


@pytest.mark.django_db
def test_phase_follows_the_settings_and_the_clock(event):
    before = LINKS_AT - timedelta(minutes=1)
    assert phase(event, before) == 'off'
    event.settings.preregistration_enabled = True
    assert phase(event, before) == 'off'
    event.settings.preregistration_links_at = LINKS_AT
    assert phase(event, before) == 'signup'
    assert phase(event, LINKS_AT) == 'headstart'
    assert phase(event, SALE_START - timedelta(seconds=1)) == 'headstart'
    assert phase(event, SALE_START) == 'open'
    # The sale start moved before the link time (in the event's own settings):
    # from the sale start on, the sale is open whatever the link time says.
    event.presale_start = LINKS_AT - timedelta(days=3)
    assert phase(event, LINKS_AT - timedelta(days=2)) == 'open'
    assert phase(event, LINKS_AT - timedelta(days=4)) == 'signup'
    event.presale_start = None
    assert phase(event, before) == 'off'


@pytest.mark.django_db
def test_signup_stores_email_locale_and_time(client, open_event):
    start = now()
    r = client.post(url(open_event), {'email': 'ann@example.org'})
    assert_confirmed(r, open_event)
    [s] = signups(open_event)
    assert s.email == 'ann@example.org'
    assert s.locale == 'en'
    assert start <= s.created <= now()
    assert s.voucher is None and s.sent is None


@pytest.mark.django_db
def test_signup_stores_the_shops_language(client, open_event):
    open_event.settings.locales = ['en', 'nl']
    client.cookies['pretix_language'] = 'nl'
    client.post(url(open_event), {'email': 'ann@example.org'})
    [s] = signups(open_event)
    assert s.locale == 'nl'


@pytest.mark.django_db
def test_signup_again_in_other_case_stores_one(client, open_event):
    sign_up(client, open_event, {'email': ' Ann@Example.ORG '})
    r = client.post(url(open_event), {'email': 'ann@example.org'})
    assert_confirmed(r, open_event)
    assert [s.email for s in signups(open_event)] == ['ann@example.org']


@pytest.mark.django_db
def test_signup_again_shows_the_same_message(client, open_event):
    _, first = sign_up(client, open_event, {'email': 'ann@example.org'})
    _, again = sign_up(client, open_event, {'email': 'ann@example.org'})
    assert first == again == [CONFIRMED]


@pytest.mark.django_db
def test_honeypot_filled_stores_nothing_and_confirms(client, open_event):
    r = client.post(url(open_event), {'email': 'bot@example.org', 'website': 'https://spam.example'})
    assert_confirmed(r, open_event)
    assert signups(open_event) == []


@pytest.mark.django_db
def test_rate_limited_stores_nothing_and_confirms(client, open_event, monkeypatch):
    calls = []

    def limited(key, *parameters, **kwargs):
        calls.append((key, parameters, kwargs))
        return True

    monkeypatch.setattr(views, 'rate_limit', limited)
    r = client.post(url(open_event), {'email': 'ann@example.org'})
    assert_confirmed(r, open_event)
    assert signups(open_event) == []
    [(key, parameters, kwargs)] = calls
    assert key == 'preregistration'
    assert parameters == (open_event.pk,)
    assert kwargs['include_ip_from_request'] is r.wsgi_request
    assert (kwargs['max_num'], kwargs['expire_time']) == (5, 3600)


@pytest.mark.django_db
def test_not_rate_limited_asks_and_stores(client, open_event, monkeypatch):
    calls = []
    monkeypatch.setattr(views, 'rate_limit', lambda *a, **k: calls.append(a) or False)
    client.post(url(open_event), {'email': 'ann@example.org'})
    assert len(calls) == 1
    assert len(signups(open_event)) == 1


@pytest.mark.django_db
@pytest.mark.parametrize('email,message', [
    ('not-an-address', 'Enter a valid email address.'),
    ('', 'Enter your email address.'),
    ('   ', 'Enter your email address.'),
])
def test_invalid_address_shows_the_error_and_stores_nothing(client, open_event, email, message):
    r = client.post(url(open_event), {'email': email})
    assert r.status_code == 302
    assert messages_of(r) == [message]
    assert signups(open_event) == []


@pytest.mark.django_db
@pytest.mark.parametrize('when', ['headstart', 'open', 'off'])
def test_signup_outside_the_signup_phase_is_refused(client, open_event, when):
    if when == 'headstart':
        open_event.settings.preregistration_links_at = now() - timedelta(hours=1)
    elif when == 'open':
        open_event.settings.preregistration_links_at = now() - timedelta(hours=2)
        open_event.presale_start = now() - timedelta(hours=1)
        open_event.save()
    else:
        open_event.settings.preregistration_enabled = False
    r = client.post(url(open_event), {'email': 'ann@example.org'})
    assert r.status_code == 302
    assert messages_of(r) == [CLOSED]
    assert signups(open_event) == []


@pytest.mark.django_db
def test_signup_on_event_without_plugin_is_404(client, open_event):
    open_event.plugins = ''
    open_event.save()
    r = client.post(url(open_event), {'email': 'ann@example.org'})
    assert r.status_code == 404
    assert signups(open_event) == []


@pytest.mark.django_db
def test_get_is_not_allowed(client, open_event):
    assert client.get(url(open_event)).status_code == 405


@pytest.mark.django_db
def test_honeypot_while_closed_still_confirms(client, open_event):
    open_event.settings.preregistration_links_at = now() - timedelta(hours=1)
    r = client.post(url(open_event), {'email': 'bot@example.org', 'website': 'https://spam.example'})
    assert_confirmed(r, open_event)
    assert signups(open_event) == []


@pytest.mark.django_db
@pytest.mark.parametrize('closed,email', [(True, 'ann@example.org'), (False, 'not-an-address')])
def test_a_refused_signup_does_not_count_towards_the_limit(client, open_event, monkeypatch, closed, email):
    calls = []
    monkeypatch.setattr(views, 'rate_limit', lambda *a, **k: calls.append(a) or False)
    if closed:
        open_event.settings.preregistration_links_at = now() - timedelta(hours=1)
    client.post(url(open_event), {'email': email})
    assert calls == []


@pytest.mark.django_db
def test_signup_needs_the_csrf_token(open_event):
    r = Client(enforce_csrf_checks=True).post(url(open_event), {'email': 'ann@example.org'})
    assert r.status_code == 403
    assert signups(open_event) == []
