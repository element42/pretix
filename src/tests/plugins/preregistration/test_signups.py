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
from django.utils import translation
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from pretix.base.models import LogEntry, OutgoingMail, Team, User, Voucher
from pretix.base.services.mail import delete_old_emails
from pretix.base.signals import register_data_shredders
from pretix.plugins.preregistration import pass_
from pretix.plugins.preregistration.models import Preregistration
from pretix.plugins.preregistration.settings import DELETED, RESENT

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
    """Sign-ups whose links went out at AT, their emails two minutes old (a
    resend within the minute is refused)."""
    signups = sign_up(event, *emails, locale=locale)
    pass_.send_links(event, AT)
    with scopes_disabled():
        OutgoingMail.objects.filter(event=event).update(created=now() - timedelta(minutes=2))
    return [fresh(s) for s in signups]


def rows(response):
    soup = BeautifulSoup(response.content.decode(), 'lxml')
    return [[td.get_text(' ', strip=True) for td in tr.find_all('td')] for tr in soup.select('table.signups tbody tr')]


def resent(signup):
    with scopes_disabled():
        return LogEntry.objects.filter(action_type=RESENT, data__contains='"signup": {}'.format(signup.pk)).count()


# The list


@pytest.mark.django_db
def test_list_shows_address_language_time_link_and_tickets(event, quota, staff):
    a, = sent(event, quota, 'a@example.org', locale='nl')
    sign_up(event, 'b@example.org')
    with scopes_disabled():
        Voucher.objects.filter(pk=a.voucher_id).update(redeemed=2)
    found = {r[0]: r for r in rows(staff.get(BASE))}
    assert set(found) == {'a@example.org', 'b@example.org'}
    assert found['a@example.org'][1] == 'Dutch'     # the language's name
    assert a.voucher.code in found['a@example.org'][3]
    assert found['a@example.org'][-2] == '2'        # tickets bought
    assert found['b@example.org'][-2] == '0'
    assert found['b@example.org'][3] == '–'         # no link yet


@pytest.mark.django_db
def test_list_pages_oldest_first(event, quota, staff):
    sign_up(event, *['p{:03d}@example.org'.format(i) for i in range(101)])
    first = [r[0] for r in rows(staff.get(BASE))]
    assert len(first) == 100 and first[0] == 'p000@example.org' and first[-1] == 'p099@example.org'
    assert [r[0] for r in rows(staff.get(BASE + '?page=2'))] == ['p100@example.org']


@pytest.mark.django_db
def test_list_shows_the_outgoing_mails_state(event, quota, staff):
    a, = sent(event, quota, 'a@example.org')
    with scopes_disabled():
        assert a.mail_id and OutgoingMail.objects.get(pk=a.mail_id).status == OutgoingMail.STATUS_SENT
        OutgoingMail.objects.filter(pk=a.mail_id).update(status=OutgoingMail.STATUS_FAILED)
    [row] = rows(staff.get(BASE))
    assert 'failed' in row[4]
    # Without the outgoing mail permission, the state without a link to it.
    assert '/outgoingmail' not in staff.get(BASE).content.decode()


@pytest.mark.django_db
def test_list_links_mail_and_voucher_with_their_permissions(event, organizer, quota, client):
    a, = sent(event, quota, 'a@example.org')
    user = User.objects.create_user('admin@example.org', 'admin')
    team = Team.objects.create(organizer=organizer, all_event_permissions=True, all_organizer_permissions=True)
    team.members.add(user)
    team.limit_events.add(event)
    client.force_login(user)
    soup = BeautifulSoup(client.get(BASE).content.decode(), 'lxml')
    hrefs = [x['href'] for x in soup.select('table.signups a')]
    assert any('/outgoingmail' in h or '/outgoingmails/' in h for h in hrefs)
    assert any('/vouchers/{}/'.format(a.voucher_id) in h for h in hrefs)


@pytest.mark.django_db
def test_voucher_shows_without_link_without_voucher_permission(event, quota, staff):
    a, = sent(event, quota, 'a@example.org')
    content = staff.get(BASE).content.decode()
    assert a.voucher.code in content
    assert '/vouchers/{}/'.format(a.voucher_id) not in content


@pytest.mark.django_db
def test_list_shows_a_mail_pretix_no_longer_keeps(event, quota, staff):
    # pretix deletes old outgoing mail; the sign-up stays, without it.
    a, = sent(event, quota, 'a@example.org')
    with scopes_disabled():
        old = now() - timedelta(days=400)
        OutgoingMail.objects.filter(pk=a.mail_id).update(created=old, sent=old)
    delete_old_emails(sender=None)
    assert fresh(a).mail_id is None
    [row] = rows(staff.get(BASE))
    assert 'no longer kept' in row[4]


@pytest.mark.django_db
def test_list_marks_expired_and_used_up_links_without_send_again(event, quota, staff):
    e, u, ok = sent(event, quota, 'e@example.org', 'u@example.org', 'ok@example.org')
    with scopes_disabled():
        Voucher.objects.filter(pk=e.voucher_id).update(valid_until=now() - timedelta(minutes=1))
        Voucher.objects.filter(pk=u.voucher_id).update(redeemed=4, max_usages=4)
    response = staff.get(BASE)
    found = {r[0]: r for r in rows(response)}
    assert '(expired)' in found['e@example.org'][3]
    assert '(used up)' in found['u@example.org'][3]
    soup = BeautifulSoup(response.content.decode(), 'lxml')
    sends = [f['action'] for f in soup.select('form[action]') if f['action'].endswith('/send/')]
    assert sends == [BASE + '{}/send/'.format(ok.pk)]


@pytest.mark.django_db
def test_a_reader_sees_no_buttons(event, organizer, quota, client):
    sent(event, quota, 'a@example.org')
    reader = client_with(client, organizer, event, **{'event.orders:read': True})
    content = reader.get(BASE).content.decode()
    assert '/send/' not in content and '/delete/' not in content


@pytest.mark.django_db
def test_the_settings_page_links_the_list(event, quota, logged_in_client):
    content = logged_in_client.get('/control/event/dummy/dummy/preregistration/').content.decode()
    assert BASE in content


@pytest.mark.django_db
def test_settings_without_order_permission_do_not_link_the_list(event, organizer, quota, client):
    c = client_with(client, organizer, event, **{'event.settings.general:write': True})
    content = c.get('/control/event/dummy/dummy/preregistration/').content.decode()
    assert BASE not in content


@pytest.mark.django_db
def test_an_orders_reader_finds_the_list_in_the_menu(event, organizer, quota, client):
    reader = client_with(client, organizer, event, **{'event.orders:read': True})
    content = reader.get('/control/event/dummy/dummy/').content.decode()
    assert BASE in content
    assert '/control/event/dummy/dummy/preregistration/"' not in content


@pytest.mark.django_db
def test_pages_are_not_found_without_the_plugin(event, quota, staff):
    a, = sign_up(event, 'a@example.org')
    event.plugins = ''
    event.save()
    assert staff.get(BASE).status_code == 404
    assert staff.get(BASE + 'export/').status_code == 404
    assert staff.post(BASE + '{}/delete/'.format(a.pk)).status_code == 404
    assert staff.post(BASE + '{}/send/'.format(a.pk)).status_code == 404
    with scopes_disabled():
        assert Preregistration.objects.filter(pk=a.pk).exists()


@pytest.mark.django_db
def test_list_needs_event_permission(event, organizer, quota, client):
    a, = sign_up(event, 'a@example.org')
    reader = client_with(client, organizer, event, **{'event.orders:read': True})
    assert reader.get(BASE).status_code == 200
    assert reader.get(BASE + 'export/').status_code == 200
    assert reader.get(BASE + '{}/delete/'.format(a.pk)).status_code == 403
    assert reader.post(BASE + '{}/delete/'.format(a.pk)).status_code == 403
    assert reader.post(BASE + '{}/send/'.format(a.pk)).status_code == 403
    Team.objects.filter(organizer=organizer).update(limit_event_permissions={})
    assert reader.get(BASE).status_code == 403
    assert reader.get(BASE + 'export/').status_code == 403
    with scopes_disabled():
        assert Preregistration.objects.filter(pk=a.pk).exists()


# The CSV


@pytest.mark.django_db
def test_csv_has_the_columns(event, quota, staff):
    event.settings.timezone = 'Europe/Amsterdam'
    a, = sent(event, quota, 'a@example.org', locale='nl')
    sign_up(event, 'b@example.org')
    response = staff.get(BASE + 'export/')
    assert response['Content-Type'].startswith('text/csv')
    assert 'attachment' in response['Content-Disposition']
    assert response.content.startswith(b'\xef\xbb\xbf')
    table = list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))
    assert table[0] == ['Email', 'Language', 'Signed up', 'Link sent', 'Voucher code', 'Tickets bought']
    by_email = {r[0]: r for r in table[1:]}
    assert by_email['a@example.org'][1] == 'nl'
    assert by_email['a@example.org'][3] == '2030-01-08 16:01:00'   # AT, in Amsterdam
    assert by_email['a@example.org'][4] == a.voucher.code
    assert by_email['a@example.org'][5] == '0'
    assert by_email['b@example.org'][3:] == ['', '', '0']


@pytest.mark.django_db
def test_csv_keeps_an_address_from_being_a_formula(event, quota, staff):
    sign_up(event, '=cmd|x@example.org', '+1@example.org', '-1@example.org', '@a@example.org')
    content = staff.get(BASE + 'export/').content.decode('utf-8-sig')
    emails = [r[0] for r in list(csv.reader(io.StringIO(content)))[1:]]
    assert sorted(emails) == sorted(["'=cmd|x@example.org", "'+1@example.org", "'-1@example.org", "'@a@example.org"])


# Delete


@pytest.mark.django_db
def test_delete_asks_first(event, quota, staff):
    a, = sign_up(event, 'a@example.org')
    response = staff.get(BASE + '{}/delete/?page=2'.format(a.pk))
    assert response.status_code == 200
    content = response.content.decode()
    assert 'a@example.org' in content and 'name="page" value="2"' in content
    with scopes_disabled():
        assert Preregistration.objects.filter(pk=a.pk).exists()


@pytest.mark.django_db
def test_delete_removes_one_signup_and_logs_it(event, quota, staff):
    a, b = sign_up(event, 'a@example.org', 'b@example.org')
    response = staff.post(BASE + '{}/delete/'.format(a.pk), {'page': '3'})
    assert response.status_code == 302 and response['Location'] == BASE + '?page=3'
    with scopes_disabled():
        assert list(Preregistration.objects.values_list('email', flat=True)) == ['b@example.org']
        entry = LogEntry.objects.get(action_type=DELETED)
        # No address in the log: deleting the sign-up removes it.
        assert entry.parsed_data == {'signup': a.pk}
        assert entry.user.email == 'staff@example.org'


@pytest.mark.django_db
def test_delete_through_the_list_releases_the_hold(event, quota, staff):
    event.settings.preregistration_reserve = 8
    a, = sent(event, quota, 'a@example.org')
    assert a.voucher.block_quota
    staff.post(BASE + '{}/delete/'.format(a.pk))
    with scopes_disabled():
        assert not Voucher.objects.get(pk=a.voucher_id).block_quota


@pytest.mark.django_db
def test_redirect_ignores_a_page_that_is_not_a_number(event, quota, staff):
    a, = sign_up(event, 'a@example.org')
    response = staff.post(BASE + '{}/delete/'.format(a.pk), {'page': 'https://evil.example/'})
    assert response['Location'] == BASE


@pytest.mark.django_db
def test_another_events_signup_is_not_found(event, other_event, quota, staff):
    other, = sign_up(other_event, 'x@example.org')
    assert staff.get(BASE + '{}/delete/'.format(other.pk)).status_code == 404
    assert staff.post(BASE + '{}/delete/'.format(other.pk)).status_code == 404
    assert staff.post(BASE + '{}/send/'.format(other.pk)).status_code == 404
    with scopes_disabled():
        assert Preregistration.objects.filter(pk=other.pk).exists()


# Send again


@pytest.mark.django_db
def test_send_again_mails_the_same_link(event, quota, staff):
    a, = sent(event, quota, 'a@example.org')
    first = a.mail_id
    djmail.outbox = []
    assert staff.get(BASE + '{}/send/'.format(a.pk)).status_code == 405
    assert staff.post(BASE + '{}/send/'.format(a.pk)).status_code == 302
    [m] = djmail.outbox
    assert m.to == ['a@example.org'] and a.voucher.code in m.body
    again = fresh(a)
    assert again.voucher_id == a.voucher_id and again.sent == a.sent
    assert again.mail_id and again.mail_id != first
    with scopes_disabled():
        assert Voucher.objects.filter(event=event).count() == 1
    assert resent(a) == 1


@pytest.mark.django_db
def test_send_again_states_the_whole_hours_and_tickets_left(event, quota, staff):
    event.settings.preregistration_uses = 4
    a, = sent(event, quota, 'a@example.org')
    with scopes_disabled():
        Voucher.objects.filter(pk=a.voucher_id).update(valid_until=now() + timedelta(hours=5, minutes=30), redeemed=1)
    djmail.outbox = []
    staff.post(BASE + '{}/send/'.format(a.pk))
    [m] = djmail.outbox
    assert 'valid for 5 hours' in m.body
    assert 'up to 3 tickets' in m.body


@pytest.mark.django_db
def test_send_again_with_one_hour_and_one_ticket_left(event, quota, staff):
    event.settings.preregistration_uses = 4
    a, = sent(event, quota, 'a@example.org')
    with scopes_disabled():
        Voucher.objects.filter(pk=a.voucher_id).update(valid_until=now() + timedelta(hours=1, minutes=50), redeemed=3)
    djmail.outbox = []
    staff.post(BASE + '{}/send/'.format(a.pk))
    [m] = djmail.outbox
    assert 'valid for 1 hour.' in m.body
    assert 'up to 1 ticket,' in m.body


@pytest.mark.parametrize('reserve,open_,words', [
    (0, False, 'buy up to 4 tickets, before the sale'),
    (8, False, 'until then we hold 4 tickets for you'),
    (8, True, 'is open, and with'),
])
@pytest.mark.django_db
def test_send_again_takes_the_text_for_now(event, quota, staff, reserve, open_, words):
    event.settings.preregistration_uses = 4
    event.settings.preregistration_reserve = reserve
    a, = sent(event, quota, 'a@example.org')
    if open_:
        event.presale_start = now() - timedelta(minutes=1)
        event.save()
    djmail.outbox = []
    staff.post(BASE + '{}/send/'.format(a.pk))
    [m] = djmail.outbox
    assert words in m.body


@pytest.mark.django_db
def test_send_again_refuses_without_a_working_link(event, quota, staff):
    revoked, expiring, endless, used, recent = sent(
        event, quota, 'r@example.org', 'x@example.org', 'n@example.org', 'u@example.org', 'j@example.org')
    unsent, = sign_up(event, 'u0@example.org')   # after the pass: no link
    with scopes_disabled():
        Voucher.objects.filter(pk=revoked.voucher_id).delete()
        Voucher.objects.filter(pk=expiring.voucher_id).update(valid_until=now() + timedelta(minutes=59))
        Voucher.objects.filter(pk=endless.voucher_id).update(valid_until=None)
        Voucher.objects.filter(pk=used.voucher_id).update(redeemed=4, max_usages=4)
        OutgoingMail.objects.filter(pk=recent.mail_id).update(created=now())
    djmail.outbox = []
    for s, why in ((unsent, 'no link yet'), (revoked, 'revoked'), (expiring, 'within the hour'),
                   (endless, 'no expiry'), (used, 'all its tickets'), (recent, 'less than a minute ago')):
        response = staff.post(BASE + '{}/send/'.format(s.pk), follow=True)
        content = response.content.decode()
        assert 'alert-danger' in content and why in content, s.email
        assert fresh(s).mail_id == s.mail_id and resent(s) == 0
    assert djmail.outbox == []


@pytest.mark.parametrize('change', ['offline', 'ended'])
@pytest.mark.django_db
def test_send_again_refuses_while_the_shop_is_not_open(event, quota, staff, change):
    a, = sent(event, quota, 'a@example.org')
    if change == 'offline':
        event.live = False
    else:
        event.presale_end = now() - timedelta(minutes=1)
    event.save()
    djmail.outbox = []
    content = staff.post(BASE + '{}/send/'.format(a.pk), follow=True).content.decode()
    assert 'The shop is not open' in content
    assert djmail.outbox == [] and resent(a) == 0


@pytest.mark.django_db
def test_send_again_of_a_deleted_signup_is_not_found(event, quota, staff):
    a, = sent(event, quota, 'a@example.org')
    with scopes_disabled():
        Preregistration.objects.filter(pk=a.pk).delete()
    djmail.outbox = []
    assert staff.post(BASE + '{}/send/'.format(a.pk)).status_code == 404
    assert djmail.outbox == []


# Log entries


@pytest.mark.django_db
def test_log_entries_display(event):
    with translation.override('en'):
        assert str(event.log_action(DELETED, data={'signup': 1}).display()) == 'Preregistration: a sign-up was deleted.'
        assert str(event.log_action(RESENT, data={'signup': 1}).display()) == \
            "Preregistration: a sign-up's link was sent again."


# The data shredder


def shredder(event):
    for receiver, response in register_data_shredders.send(event):
        for cls in (response if isinstance(response, (list, tuple)) else [response]):
            if cls.identifier == 'preregistration':
                return cls(event)


@pytest.mark.django_db
def test_shredder_is_offered_for_the_event(event):
    with scope(organizer=event.organizer):
        assert 'preregistration' in event.get_data_shredders()


@pytest.mark.django_db
def test_shredder_says_it_leaves_outgoing_mail_to_the_email_shredder(event):
    s = shredder(event)
    assert s is not None
    assert '"Emails"' in str(s.description)


@pytest.mark.django_db
def test_shredder_names_the_email_shredder_in_the_language_shown(event):
    with translation.override('nl'):
        description = str(shredder(event).description)
    assert 'Dit verwijdert alle aanmeldingen' in description
    assert '"E-mails"' in description


@pytest.mark.django_db
def test_shredder_exports_then_deletes_the_signups(event, quota):
    a, = sent(event, quota, 'a@example.org')
    sign_up(event, 'b@example.org')
    s = shredder(event)
    # In the organizer's scope, as pretix's shred task runs them.
    with scope(organizer=event.organizer):
        [(name, mime, content)] = list(s.generate_files())
        assert name.endswith('.csv') and mime == 'text/csv'
        assert content.startswith('﻿')
        assert 'a@example.org' in content and 'b@example.org' in content
        s.shred_data()
    with scopes_disabled():
        assert not Preregistration.objects.filter(event=event).exists()
        # The links' vouchers stay: orders may hang on them.
        assert Voucher.objects.filter(pk=a.voucher_id).exists()


@pytest.mark.django_db
def test_delete_asks_in_the_users_language(event, quota, staff):
    a, = sign_up(event, 'a@example.org')
    User.objects.filter(email='staff@example.org').update(locale='de-informal')
    content = staff.get(BASE + '{}/delete/'.format(a.pk)).content.decode()
    assert 'Möchtest du die Anmeldung von <strong>a@example.org</strong> wirklich löschen?' in content
