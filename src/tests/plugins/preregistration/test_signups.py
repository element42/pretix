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
import csv
import io
from datetime import timedelta

import pytest
from bs4 import BeautifulSoup
from django.core import mail as djmail
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from pretix.base.models import LogEntry, OutgoingMail, Team, User, Voucher
from pretix.base.signals import register_data_shredders
from pretix.plugins.preregistration import pass_
from pretix.plugins.preregistration.models import Preregistration

from .test_pass import AT, fresh, set_up, sign_up

BASE = '/control/event/dummy/dummy/preregistration/signups/'


@pytest.fixture
def quota(event):
    return set_up(event)


def client_with(client, organizer, event, **permissions):
    user = User.objects.create_user('staff@example.org', 'staff')
    team = Team.objects.create(organizer=organizer, limit_event_permissions=permissions)
    team.members.add(user)
    team.limit_events.add(event)
    client.force_login(user)
    return client


@pytest.fixture
def staff(client, organizer, event):
    return client_with(client, organizer, event, **{'event.orders:read': True, 'event.orders:write': True})


def sent(event, quota, *emails, locale='en'):
    """Sign-ups whose links went out at AT."""
    signups = sign_up(event, *emails, locale=locale)
    pass_.send_links(event, AT)
    return [fresh(s) for s in signups]


def rows(response):
    soup = BeautifulSoup(response.content.decode(), 'lxml')
    return [[td.get_text(' ', strip=True) for td in tr.find_all('td')] for tr in soup.select('table.signups tbody tr')]


@pytest.mark.django_db
def test_list_shows_address_language_time_link_and_tickets(event, quota, staff):
    a, = sent(event, quota, 'a@example.org', locale='nl')
    sign_up(event, 'b@example.org')
    with scopes_disabled():
        Voucher.objects.filter(pk=a.voucher_id).update(redeemed=2)
    found = {r[0]: r for r in rows(staff.get(BASE))}
    assert set(found) == {'a@example.org', 'b@example.org'}
    assert 'nl' in found['a@example.org'][1]
    assert a.voucher.code in ' '.join(found['a@example.org'])
    assert found['a@example.org'][-2] == '2'      # tickets bought
    assert found['b@example.org'][-2] == '0'
    assert '–' in found['b@example.org'][3]        # no link yet


@pytest.mark.django_db
def test_list_shows_the_outgoing_mails_state(event, quota, staff):
    a, = sent(event, quota, 'a@example.org')
    with scopes_disabled():
        assert a.mail_id and OutgoingMail.objects.get(pk=a.mail_id).status == OutgoingMail.STATUS_SENT
        OutgoingMail.objects.filter(pk=a.mail_id).update(status=OutgoingMail.STATUS_FAILED)
    [row] = rows(staff.get(BASE))
    assert 'failed' in row[4]


@pytest.mark.django_db
def test_the_settings_page_links_the_list(event, quota, logged_in_client):
    content = logged_in_client.get('/control/event/dummy/dummy/preregistration/').content.decode()
    assert BASE in content


@pytest.mark.django_db
def test_csv_has_the_columns(event, quota, staff):
    a, = sent(event, quota, 'a@example.org', locale='nl')
    sign_up(event, 'b@example.org')
    response = staff.get(BASE + 'export/')
    assert response['Content-Type'].startswith('text/csv')
    assert 'attachment' in response['Content-Disposition']
    table = list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))
    assert table[0] == ['Email', 'Language', 'Signed up', 'Link sent', 'Voucher code', 'Tickets bought']
    by_email = {r[0]: r for r in table[1:]}
    assert by_email['a@example.org'][1] == 'nl'
    assert by_email['a@example.org'][4] == a.voucher.code
    assert by_email['a@example.org'][5] == '0'
    assert by_email['b@example.org'][3:] == ['', '', '0']


@pytest.mark.django_db
def test_delete_removes_one_signup_and_logs_it(event, quota, staff):
    a, b = sign_up(event, 'a@example.org', 'b@example.org')
    assert staff.get(BASE + '{}/delete/'.format(a.pk)).status_code == 405
    response = staff.post(BASE + '{}/delete/'.format(a.pk))
    assert response.status_code == 302
    with scopes_disabled():
        assert list(Preregistration.objects.values_list('email', flat=True)) == ['b@example.org']
        entry = LogEntry.objects.get(action_type='pretix.plugins.preregistration.deleted')
        # No address in the log: deleting the sign-up removes it.
        assert 'a@example.org' not in entry.data


@pytest.mark.django_db
def test_delete_of_another_events_signup_is_not_found(event, other_event, quota, staff):
    other, = sign_up(other_event, 'x@example.org')
    assert staff.post(BASE + '{}/delete/'.format(other.pk)).status_code == 404
    with scopes_disabled():
        assert Preregistration.objects.filter(pk=other.pk).exists()


@pytest.mark.django_db
def test_list_needs_event_permission(event, organizer, quota, client):
    a, = sign_up(event, 'a@example.org')
    reader = client_with(client, organizer, event, **{'event.orders:read': True})
    assert reader.get(BASE).status_code == 200
    assert reader.get(BASE + 'export/').status_code == 200
    assert reader.post(BASE + '{}/delete/'.format(a.pk)).status_code == 403
    assert reader.post(BASE + '{}/send/'.format(a.pk)).status_code == 403
    Team.objects.filter(organizer=organizer).update(limit_event_permissions={})
    assert reader.get(BASE).status_code == 403
    assert reader.get(BASE + 'export/').status_code == 403
    with scopes_disabled():
        assert Preregistration.objects.filter(pk=a.pk).exists()


@pytest.mark.django_db
def test_send_again_mails_the_same_link(event, quota, staff):
    a, = sent(event, quota, 'a@example.org')
    first = a.mail_id
    djmail.outbox = []
    assert staff.post(BASE + '{}/send/'.format(a.pk)).status_code == 302
    [m] = djmail.outbox
    assert m.to == ['a@example.org'] and a.voucher.code in m.body
    again = fresh(a)
    assert again.voucher_id == a.voucher_id and again.sent == a.sent
    assert again.mail_id and again.mail_id != first
    with scopes_disabled():
        assert Voucher.objects.filter(event=event).count() == 1
        assert LogEntry.objects.filter(action_type='pretix.plugins.preregistration.resent').count() == 1


@pytest.mark.django_db
def test_send_again_states_the_hours_left(event, quota, staff):
    a, = sent(event, quota, 'a@example.org')
    with scopes_disabled():
        Voucher.objects.filter(pk=a.voucher_id).update(valid_until=now() + timedelta(hours=5, minutes=30))
    djmail.outbox = []
    staff.post(BASE + '{}/send/'.format(a.pk))
    [m] = djmail.outbox
    assert 'valid for 6 hours' in m.body


@pytest.mark.django_db
def test_send_again_refuses_without_a_working_link(event, quota, staff):
    revoked, expired = sent(event, quota, 'r@example.org', 'e@example.org')
    unsent, = sign_up(event, 'u@example.org')   # after the pass: no link
    with scopes_disabled():
        Voucher.objects.filter(pk=revoked.voucher_id).delete()
        Voucher.objects.filter(pk=expired.voucher_id).update(valid_until=now() - timedelta(minutes=1))
    djmail.outbox = []
    for s in (unsent, revoked, expired):
        response = staff.post(BASE + '{}/send/'.format(s.pk), follow=True)
        assert 'alert-danger' in response.content.decode()
    assert djmail.outbox == []


def shredder(event):
    for receiver, response in register_data_shredders.send(event):
        for cls in (response if isinstance(response, (list, tuple)) else [response]):
            if cls.identifier == 'preregistration':
                return cls(event)


@pytest.mark.django_db
def test_shredder_says_it_leaves_outgoing_mail_to_the_email_shredder(event):
    s = shredder(event)
    assert s is not None
    assert 'Emails' in str(s.description)


@pytest.mark.django_db
def test_shredder_exports_then_deletes_the_signups(event, quota):
    a, = sent(event, quota, 'a@example.org')
    sign_up(event, 'b@example.org')
    s = shredder(event)
    # In the organizer's scope, as pretix's shred task runs them.
    with scope(organizer=event.organizer):
        [(name, mime, content)] = list(s.generate_files())
        assert name.endswith('.csv') and mime == 'text/csv'
        assert 'a@example.org' in content and 'b@example.org' in content
        s.shred_data()
    with scopes_disabled():
        assert not Preregistration.objects.filter(event=event).exists()
        # The links' vouchers stay: orders may hang on them.
        assert Voucher.objects.filter(pk=a.voucher_id).exists()


@pytest.mark.django_db
def test_shredder_names_the_email_shredder_in_the_language_shown(event):
    from django.utils import translation
    with translation.override('nl'):
        description = str(shredder(event).description)
    assert 'Dit verwijdert alle aanmeldingen' in description
    assert '"E-mails"' in description
