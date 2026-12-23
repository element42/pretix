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
from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest
from bs4 import BeautifulSoup
from django.contrib.messages import get_messages
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import translation
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.plugins.preregistration import views
from pretix.plugins.preregistration.models import Preregistration
from pretix.plugins.preregistration.settings import phase

from .conftest import SALE_START

CONFIRMED = "You are signed up. We will email you a personal link before the public sale."
CLOSED = "Signing up has closed."
TOO_MANY = ("Many people on your network have just signed up. Try again in an hour, or use another network, "
            "for instance mobile data.")
# A public address (not a documentation range, which Python counts as private):
# pretix does not rate-limit an address it cannot tell.
VISITOR = '93.184.216.34'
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


def page_of(r):
    """The page a redirect goes to, without its fragment."""
    return r['Location'].split('#')[0]


def confirmation_on(content):
    """The confirmation above the sign-up block, or None."""
    found = BeautifulSoup(content, 'html.parser').select_one('#preregistration-confirmed')
    return found.get_text(strip=True) if found else None


def sign_up(client, event, data):
    """Posts the sign-up and opens the page it goes back to, as a browser does, which
    shows and so clears pretix's messages and the confirmation. Returns what that
    page showed: pretix's messages and the confirmation."""
    r = client.post(url(event), data)
    shown = messages_of(r)
    if r.status_code == 302:
        confirmation = confirmation_on(client.get(page_of(r)).content)
        if confirmation:
            shown.append(confirmation)
    return r, shown


def signups(event):
    with scopes_disabled():
        return list(Preregistration.objects.filter(event=event))


def assert_confirmed(client, r, event, block='#preregistration-signup'):
    """Back on the event page, at the confirmation, which stands directly above the
    sign-up block, not among pretix's messages at the top, takes the focus from the
    fragment (tabindex) and is read out (role), and shows once."""
    assert r.status_code == 302
    assert r['Location'] == '/{}/{}/#preregistration-confirmed'.format(event.organizer.slug, event.slug)
    assert messages_of(r) == []
    page = BeautifulSoup(client.get(page_of(r)).content, 'html.parser')
    confirmed = page.select_one('#preregistration-confirmed')
    assert confirmed.get_text(strip=True) == CONFIRMED
    assert confirmed['role'] == 'alert' and confirmed['tabindex'] == '-1'
    assert confirmed.find_next_sibling() is page.select_one(block)
    assert confirmation_on(client.get(page_of(r)).content) is None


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
    assert_confirmed(client, r, open_event)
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
    assert_confirmed(client, r, open_event)
    assert [s.email for s in signups(open_event)] == ['ann@example.org']


@pytest.mark.django_db
def test_signup_again_shows_the_same_message(client, open_event):
    _, first = sign_up(client, open_event, {'email': 'ann@example.org'})
    _, again = sign_up(client, open_event, {'email': 'ann@example.org'})
    assert first == again == [CONFIRMED]


@pytest.mark.django_db
def test_honeypot_filled_stores_nothing_and_confirms(client, open_event):
    r = client.post(url(open_event), {'email': 'bot@example.org', 'website': 'https://spam.example'})
    assert_confirmed(client, r, open_event)
    assert signups(open_event) == []


class Limiter:
    """Counts as pretix's rate_limit does with Redis, which the tests do not have."""
    def __init__(self):
        self.counts = Counter()

    def __call__(self, key, *parameters, max_num, expire_time, increase=True):
        assert expire_time == 3600
        self.counts[key, *parameters] += increase
        return self.counts[key, *parameters] > max_num


@pytest.fixture
def limiter(monkeypatch):
    limiter = Limiter()
    monkeypatch.setattr(views, 'rate_limit', limiter)
    monkeypatch.setattr(views, 'SIGNUPS_PER_NETWORK', 2)
    return limiter


def post_from(client, event, email, ip=VISITOR):
    """Signs up from the address; what the block then shows: its confirmation and its error."""
    r = client.post(url(event), {'email': email}, REMOTE_ADDR=ip)
    page = BeautifulSoup(client.get(page_of(r)).content, 'html.parser')
    error = page.select_one('#preregistration-signup .field-error')
    return confirmation_on(str(page)), error and error.get_text(strip=True), page


@pytest.mark.django_db
def test_above_the_limit_a_visitor_is_told_and_nothing_is_stored(client, open_event, limiter, caplog):
    for email in ('ann@example.org', 'bob@example.org'):
        assert post_from(client, open_event, email)[:2] == (CONFIRMED, None)
    confirmation, error, page = post_from(client, open_event, 'eve@example.org')
    assert confirmation is None
    assert error == TOO_MANY
    # The address stays in the field, to send it again later.
    assert page.select_one('#preregistration-signup input[type=email]')['value'] == 'eve@example.org'
    assert [s.email for s in signups(open_event)] == ['ann@example.org', 'bob@example.org']
    [record] = [r for r in caplog.records if r.name == views.__name__]
    assert open_event.slug in record.getMessage()
    assert 'eve@' not in record.getMessage() and VISITOR not in record.getMessage()
    # Shown once: opening the page again shows an empty block.
    again = client.get('/{}/{}/'.format(open_event.organizer.slug, open_event.slug)).content.decode()
    assert TOO_MANY not in again and 'eve@example.org' not in again


@pytest.mark.django_db
def test_above_the_limit_a_known_address_gets_the_same_answer(client, open_event, limiter):
    # Else the answer would tell who has signed up.
    for email in ('ann@example.org', 'bob@example.org'):
        post_from(client, open_event, email)
    known, unknown = post_from(client, open_event, 'ann@example.org'), post_from(client, open_event, 'eve@example.org')
    assert known[:2] == unknown[:2] == (None, TOO_MANY)


@pytest.mark.django_db
def test_another_network_is_not_limited(client, open_event, limiter):
    for email in ('ann@example.org', 'bob@example.org', 'eve@example.org'):
        post_from(client, open_event, email)
    assert post_from(client, open_event, 'eve@example.org', ip='9.9.9.9')[0] == CONFIRMED


def test_the_limit_fits_a_shared_network():
    # A mobile provider or an office puts many visitors behind one address.
    assert (views.SIGNUPS_PER_NETWORK, views.SIGNUP_WINDOW) == (100, 3600)


@pytest.mark.django_db
def test_not_rate_limited_asks_and_stores(client, open_event, limiter):
    client.post(url(open_event), {'email': 'ann@example.org'}, REMOTE_ADDR=VISITOR)
    assert limiter.counts == {('preregistration', open_event.pk, VISITOR): 1}
    assert len(signups(open_event)) == 1


@pytest.mark.django_db
def test_an_ipv6_visitor_is_limited_per_64(client, open_event, limiter):
    # A visitor holds a whole /64 and could rotate through it.
    client.post(url(open_event), {'email': 'ann@example.org'}, REMOTE_ADDR='2a01:4f8:1:2::1')
    client.post(url(open_event), {'email': 'bob@example.org'}, REMOTE_ADDR='2a01:4f8:1:2:ffff::9')
    assert limiter.counts == {('preregistration', open_event.pk, '2a01:4f8:1:2::/64'): 2}


@pytest.mark.django_db
def test_an_address_pretix_cannot_tell_is_not_limited(client, open_event, monkeypatch):
    calls = []
    monkeypatch.setattr(views, 'rate_limit', lambda *a, **k: calls.append(a) or True)
    client.post(url(open_event), {'email': 'ann@example.org'}, REMOTE_ADDR='10.0.0.1')
    assert calls == []
    assert len(signups(open_event)) == 1


@pytest.mark.django_db
def test_a_repeated_signup_does_not_count_towards_the_limit(client, open_event, limiter):
    # Pressing the button again must not keep a housemate from signing up.
    for _ in range(3):
        r = client.post(url(open_event), {'email': 'Ann@example.org'}, REMOTE_ADDR=VISITOR)
        assert_confirmed(client, r, open_event)
    assert limiter.counts == {('preregistration', open_event.pk, VISITOR): 1}
    assert len(signups(open_event)) == 1


@pytest.mark.django_db
@pytest.mark.parametrize('email,message', [
    ('not-an-address', 'Enter a valid email address.'),
    ('', 'Enter your email address.'),
    ('   ', 'Enter your email address.'),
])
def test_invalid_address_shows_the_error_and_stores_nothing(client, open_event, email, message):
    # The error goes to the field, not to the page's messages (see test_event_page).
    r = client.post(url(open_event), {'email': email})
    assert r.status_code == 302
    assert messages_of(r) == []
    assert client.session['preregistration_form'] == {'event': open_event.pk, 'email': email}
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
def test_honeypot_while_closed_is_refused_as_anyone(client, open_event):
    # Once closed, the page has no sign-up block to confirm above: a bot gets
    # what a person gets, pretix's message that signing up has closed.
    open_event.settings.preregistration_links_at = now() - timedelta(hours=1)
    r = client.post(url(open_event), {'email': 'bot@example.org', 'website': 'https://spam.example'})
    assert r.status_code == 302
    assert r['Location'] == '/{}/{}/'.format(open_event.organizer.slug, open_event.slug)
    assert messages_of(r) == [CLOSED]
    assert 'preregistration_confirmed' not in client.session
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


@pytest.mark.django_db
@pytest.mark.parametrize('locale,confirmed,closed,required', [
    ('nl', 'U bent ingeschreven. Vóór de publieke verkoop sturen we u een persoonlijke link per e-mail.',
     'De inschrijving is gesloten.', 'Vul uw e-mailadres in.'),
    ('nl-informal', 'Je bent ingeschreven. Vóór de publieke verkoop sturen we je een persoonlijke link per e-mail.',
     'De inschrijving is gesloten.', 'Vul je e-mailadres in.'),
    ('de', 'Sie sind angemeldet. Vor dem öffentlichen Verkauf senden wir Ihnen einen persönlichen Link per E-Mail.',
     'Die Anmeldung ist geschlossen.', 'Geben Sie Ihre E-Mail-Adresse ein.'),
    ('de-informal', 'Du bist angemeldet. Vor dem öffentlichen Verkauf senden wir dir einen persönlichen Link per E-Mail.',
     'Die Anmeldung ist geschlossen.', 'Gib deine E-Mail-Adresse ein.'),
])
def test_signup_texts_are_translated(client, open_event, locale, confirmed, closed, required):
    open_event.settings.locales = ['en', locale]
    client.cookies['pretix_language'] = locale
    _, shown = sign_up(client, open_event, {'email': 'ann@example.org'})
    assert shown == [confirmed]
    with translation.override(locale):
        assert str(views.CLOSED) == closed
        assert str(views.SignupForm().fields['email'].error_messages['required']) == required


@pytest.mark.django_db
def test_ipv4_visitors_behind_a_dual_stack_socket_are_kept_apart(client, open_event, limiter):
    # An IPv4-mapped IPv6 address is its IPv4 address, not the shared ::/64.
    client.post(url(open_event), {'email': 'ann@example.org'}, REMOTE_ADDR='::ffff:93.184.216.34')
    client.post(url(open_event), {'email': 'bob@example.org'}, REMOTE_ADDR='::ffff:93.184.216.35')
    assert limiter.counts == {('preregistration', open_event.pk, '93.184.216.%d' % n): 1 for n in (34, 35)}


@pytest.mark.django_db
def test_a_refused_address_is_kept_no_longer_than_an_address_can_be(client, open_event):
    client.post(url(open_event), {'email': 'x' * 300}, REMOTE_ADDR=VISITOR)
    assert client.session['preregistration_form']['email'] == 'x' * 254


@pytest.mark.django_db
def test_signup_looks_up_the_address_by_its_lower_case_index(client, open_event):
    # The unique index is on lower(email): a lookup by email alone would not use it.
    with CaptureQueriesContext(connection) as queries:
        client.post(url(open_event), {'email': 'Ann@example.org'}, REMOTE_ADDR=VISITOR)
    lookups = [q['sql'] for q in queries.captured_queries
               if q['sql'].startswith('SELECT') and 'preregistration_preregistration' in q['sql']]
    assert lookups and all('LOWER(' in sql.upper() for sql in lookups), lookups
    assert [s.email for s in signups(open_event)] == ['ann@example.org']


@pytest.mark.django_db
def test_a_sign_up_made_at_the_same_moment_is_confirmed(client, open_event, monkeypatch):
    # Another request stores the address between the check and the insert.
    real = views.client_network

    def racing(request):
        with scopes_disabled():
            Preregistration.objects.create(event=open_event, email='ann@example.org', locale='en')
        return real(request)

    monkeypatch.setattr(views, 'client_network', racing)
    r = client.post(url(open_event), {'email': 'Ann@example.org'}, REMOTE_ADDR=VISITOR)
    assert_confirmed(client, r, open_event)
    assert len(signups(open_event)) == 1


@pytest.mark.django_db
def test_an_event_series_takes_no_sign_ups(client, open_event):
    open_event.has_subevents = True
    open_event.save()
    assert phase(open_event, LINKS_AT - timedelta(days=1)) == 'off'


@pytest.mark.django_db
def test_the_confirmation_shows_only_on_its_own_event(client, open_event, organizer):
    with scopes_disabled():
        other = organizer.events.create(name='Other', slug='other', date_from=open_event.date_from,
                                        presale_start=open_event.presale_start, live=True,
                                        plugins=open_event.plugins)
    other.settings.preregistration_enabled = True
    other.settings.preregistration_links_at = LINKS_AT
    r = client.post(url(open_event), {'email': 'ann@example.org'})
    # The other event's page, with its own sign-up block, neither shows it nor
    # clears it.
    other_page = client.get('/{}/other/'.format(organizer.slug)).content
    assert BeautifulSoup(other_page, 'html.parser').select_one('#preregistration-signup')
    assert confirmation_on(other_page) is None
    assert confirmation_on(client.get(page_of(r)).content) == CONFIRMED


@pytest.mark.django_db
def test_two_events_signed_up_for_each_show_their_confirmation(client, open_event, organizer):
    with scopes_disabled():
        other = organizer.events.create(name='Other', slug='other', date_from=open_event.date_from,
                                        presale_start=open_event.presale_start, live=True,
                                        plugins=open_event.plugins)
    other.settings.preregistration_enabled = True
    other.settings.preregistration_links_at = LINKS_AT
    first = client.post(url(open_event), {'email': 'ann@example.org'})
    second = client.post(url(other), {'email': 'ann@example.org'})
    assert confirmation_on(client.get(page_of(second)).content) == CONFIRMED
    assert confirmation_on(client.get(page_of(first)).content) == CONFIRMED


@pytest.mark.django_db
def test_a_confirmation_shows_above_the_notice_when_signing_up_closed_meanwhile(client, open_event):
    # Signed up seconds before the link time: the page that follows has the notice.
    r = client.post(url(open_event), {'email': 'ann@example.org'})
    open_event.settings.preregistration_links_at = now() - timedelta(seconds=1)
    assert_confirmed(client, r, open_event, block='#preregistration-notice')


@pytest.mark.django_db
def test_the_latest_answer_counts_between_two_tabs(client, open_event):
    # A refusal, then a confirmation in another tab: only the confirmation shows.
    client.post(url(open_event), {'email': 'not an address'})
    r = client.post(url(open_event), {'email': 'ann@example.org'})
    page = BeautifulSoup(client.get(page_of(r)).content, 'html.parser')
    assert page.select_one('#preregistration-confirmed')
    assert not page.select('.has-error')
    # A confirmation, then a refusal: only the refusal shows.
    client.post(url(open_event), {'email': 'bob@example.org'})
    r = client.post(url(open_event), {'email': 'still not an address'})
    page = BeautifulSoup(client.get(page_of(r)).content, 'html.parser')
    assert not page.select_one('#preregistration-confirmed')
    assert page.select('.has-error')


@pytest.mark.django_db
def test_a_refused_address_gets_no_confirmation(client, open_event):
    _, shown = sign_up(client, open_event, {'email': 'not an address'})
    assert shown == []
