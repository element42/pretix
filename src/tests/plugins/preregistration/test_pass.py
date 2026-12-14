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
from bs4 import BeautifulSoup
from django.core import mail as djmail
from django.core.management import CommandError, call_command
from django.utils.timezone import now
from django_scopes import scopes_disabled
from i18nfield.strings import LazyI18nString

from pretix.base.models import LogEntry, Voucher
from pretix.base.services.locking import LockTimeoutException
from pretix.base.signals import periodic_task
from pretix.plugins.preregistration import pass_
from pretix.plugins.preregistration.forms import (
    PreregistrationSettingsForm, require_link,
)
from pretix.plugins.preregistration.models import Preregistration
from pretix.plugins.preregistration.settings import (
    OPENED, SENT, SUBJECT, TAG, TEXT, TEXT_OPEN, TEXT_RESERVED, links_sent,
)

from .conftest import SALE_START

LINKS_AT = datetime(2030, 1, 8, 15, 0, tzinfo=timezone.utc)
AT = LINKS_AT + timedelta(minutes=1)


def set_up(event, size=100):
    """Turns preregistration on with a quota of `size` holding one ticket."""
    with scopes_disabled():
        item = event.items.create(name='Regular ticket', default_price=25)
        quota = event.quotas.create(name='Tickets', size=size)
        quota.items.add(item)
    event.settings.preregistration_enabled = True
    event.settings.preregistration_links_at = LINKS_AT
    event.settings.preregistration_quota = quota.pk
    return quota


@pytest.fixture
def quota(event):
    return set_up(event)


def sign_up(event, *emails, locale='en'):
    with scopes_disabled():
        return [Preregistration.objects.create(event=event, email=e, locale=locale) for e in emails]


def fresh(signup):
    with scopes_disabled():
        return Preregistration.objects.select_related('voucher').get(pk=signup.pk)


def vouchers(event):
    with scopes_disabled():
        return list(Voucher.objects.filter(event=event).order_by('pk'))


def mail_to(address):
    [m] = [m for m in djmail.outbox if m.to == [address]]
    return m


@pytest.mark.django_db
def test_nothing_before_link_time(event, quota):
    sign_up(event, 'ann@example.org')
    assert pass_.send_links(event, LINKS_AT - timedelta(seconds=1)) == 0
    assert vouchers(event) == []
    assert djmail.outbox == []


@pytest.mark.django_db
def test_each_signup_gets_one_link_at_link_time(event, quota):
    ann, bob = sign_up(event, 'ann@example.org', 'bob@example.org')
    assert pass_.send_links(event, LINKS_AT) == 2
    for s in (ann, bob):
        s = fresh(s)
        v = s.voucher
        assert s.sent == LINKS_AT
        assert v.quota_id == quota.pk and v.item_id is None
        assert v.max_usages == 4
        assert v.valid_until == LINKS_AT + timedelta(hours=48)
        assert v.allow_before_presale_start
        assert v.tag == TAG
        assert not v.block_quota
        # The address stays with the sign-up only, so deleting the sign-up removes it.
        assert s.email not in v.comment
        m = mail_to(s.email)
        assert m.subject == 'Your personal ticket link for Dummy'
        assert '/dummy/dummy/redeem?voucher={}'.format(v.code) in m.body
        assert 'the code {} in the ticket shop'.format(v.code) in m.body
        assert 'up to 4 tickets' in m.body and 'valid for 48 hours' in m.body
    assert len(djmail.outbox) == 2
    with scopes_disabled():
        assert LogEntry.objects.get(event=event, action_type=SENT).parsed_data == {'count': 2}


@pytest.mark.django_db
def test_link_follows_the_settings(event, quota):
    event.settings.preregistration_uses = 2
    event.settings.preregistration_hours = 12
    [ann] = sign_up(event, 'ann@example.org')
    pass_.send_links(event, AT)
    v = fresh(ann).voucher
    assert (v.max_usages, v.valid_until) == (2, AT + timedelta(hours=12))
    assert 'up to 2 tickets' in djmail.outbox[0].body and 'valid for 12 hours' in djmail.outbox[0].body


@pytest.mark.django_db
@pytest.mark.parametrize('locale, one, two', [
    ('en', 'valid for 1 hour.', 'valid for 2 hours.'),
    ('nl', 'De link is 1 uur geldig.', 'De link is 2 uur geldig.'),
    ('de', 'Der Link ist 1 Stunde gültig.', 'Der Link ist 2 Stunden gültig.'),
])
def test_the_links_hours_read_right_for_one_hour(event, quota, locale, one, two):
    event.settings.preregistration_hours = 1
    sign_up(event, 'ann@example.org', locale=locale)
    pass_.send_links(event, AT)
    event.settings.preregistration_hours = 2
    sign_up(event, 'bob@example.org', locale=locale)
    pass_.send_links(event, AT)
    assert one in djmail.outbox[0].body
    assert two in djmail.outbox[1].body


@pytest.mark.django_db
@pytest.mark.parametrize('locale,plain,held', [
    ('en', 'buy up to 1 ticket, before', 'until then we hold 1 ticket for you:'),
    ('nl', 'koopt u tot 1 ticket, nog', 'tot dan houden we 1 ticket voor u vast:'),
    ('de', 'kaufen Sie bis zu 1 Ticket, noch', 'bis dahin halten wir 1 Ticket für Sie zurück:'),
])
def test_a_link_for_one_ticket_reads_right(event, quota, locale, plain, held):
    event.settings.preregistration_uses = 1
    event.settings.preregistration_reserve = 1
    sign_up(event, 'ann@example.org', 'bob@example.org', locale=locale)
    pass_.send_links(event, AT)
    assert held in mail_to('ann@example.org').body
    assert plain in mail_to('bob@example.org').body


@pytest.mark.django_db
def test_the_filled_in_words_follow_the_texts_language(event, quota):
    # A text saved only in English, for a Dutch sign-up: the email is English,
    # so its filled-in words are too.
    event.settings.locales = ['en', 'nl']
    event.settings.preregistration_hours = 1
    event.settings.preregistration_uses = 1
    event.settings.preregistration_text = LazyI18nString({'en': 'Go to {url}: {tickets} for {duration}.'})
    sign_up(event, 'ann@example.org', locale='nl')
    pass_.send_links(event, AT)
    assert ': 1 ticket for 1 hour.' in djmail.outbox[0].body


@pytest.mark.django_db
def test_a_saved_text_with_hours_keeps_working(event, quota):
    event.settings.preregistration_hours = 3
    event.settings.preregistration_text = LazyI18nString({'en': 'Go to {url}: {hours} hours, {duration}.'})
    sign_up(event, 'ann@example.org')
    pass_.send_links(event, AT)
    assert ': 3 hours, 3 hours.' in djmail.outbox[0].body


@pytest.mark.django_db
def test_link_email_is_in_the_signups_language(event, quota):
    event.settings.locales = ['en', 'nl']
    sign_up(event, 'ann@example.org', locale='nl')
    sign_up(event, 'bob@example.org', locale='en')
    pass_.send_links(event, AT)
    assert mail_to('ann@example.org').subject == 'Uw persoonlijke ticketlink voor Dummy'
    assert 'U staat ingeschreven' in mail_to('ann@example.org').body
    assert mail_to('bob@example.org').subject == 'Your personal ticket link for Dummy'


@pytest.mark.django_db
def test_oldest_signups_hold_tickets_up_to_the_cap(event, quota):
    event.settings.preregistration_reserve = 8
    signups = sign_up(event, 'a@example.org', 'b@example.org', 'c@example.org')
    pass_.send_links(event, AT)
    assert [fresh(s).voucher.block_quota for s in signups] == [True, True, False]


@pytest.mark.django_db
def test_reserved_email_text_for_holding_links(event, quota):
    event.settings.preregistration_reserve = 4
    sign_up(event, 'a@example.org', 'b@example.org')
    pass_.send_links(event, AT)
    held, not_held = mail_to('a@example.org').body, mail_to('b@example.org').body
    # Held until the public sale opens (the pass releases them then), valid for the link's hours.
    assert 'before the sale opens to everyone, and until then we hold 4 tickets for you:' in held
    assert 'The link is valid for 48 hours.' in held
    assert 'With your personal link you can buy up to 4 tickets' in not_held
    assert 'we hold' not in not_held


@pytest.mark.django_db
def test_no_hold_without_room_in_the_quota(event):
    set_up(event, size=5)
    event.settings.preregistration_reserve = 8
    signups = sign_up(event, 'a@example.org', 'b@example.org')
    pass_.send_links(event, AT)
    # The first holds 4 of 5; one ticket is left, too few for the second.
    assert [fresh(s).voucher.block_quota for s in signups] == [True, False]


@pytest.mark.django_db
def test_second_pass_sends_nothing_new(event, quota):
    [ann] = sign_up(event, 'ann@example.org')
    assert pass_.send_links(event, AT) == 1
    first = fresh(ann).voucher
    assert pass_.send_links(event, AT + timedelta(minutes=1)) == 0
    assert fresh(ann).voucher == first
    assert len(vouchers(event)) == 1 and len(djmail.outbox) == 1
    with scopes_disabled():
        assert LogEntry.objects.filter(event=event, action_type=SENT).count() == 1


@pytest.mark.django_db
def test_late_signup_gets_a_link_after_sale_start(event, quota):
    # Signed up before the link time, and the passes until the sale start were missed.
    [ann] = sign_up(event, 'ann@example.org')
    later = SALE_START + timedelta(hours=1)
    assert pass_.send_links(event, later) == 1
    s = fresh(ann)
    assert s.sent == later and s.voucher.valid_until == later + timedelta(hours=48)


@pytest.mark.django_db
def test_pass_rechecks_the_signup_under_the_lock(event, quota, monkeypatch):
    ann, bob = sign_up(event, 'ann@example.org', 'bob@example.org')
    with scopes_disabled():
        other = Voucher.objects.create(event=event, quota=quota, tag=TAG)
    locked = pass_.lock_objects
    calls = []

    def lock(objects, **kwargs):
        if not calls:
            # Another pass links bob after this one chose him, before its lock.
            with scopes_disabled():
                Preregistration.objects.filter(pk=bob.pk).update(voucher=other, sent=AT)
        calls.append((objects, kwargs))
        return locked(objects, **kwargs)

    monkeypatch.setattr(pass_, 'lock_objects', lock)
    assert pass_.send_links(event, AT) == 1
    # The quota, which the cap and the room depend on; the event only shared,
    # as the shop's carts and orders take it.
    assert calls[0] == ([quota], {'shared_lock_objects': [event]})
    assert fresh(bob).voucher == other
    assert [m.to for m in djmail.outbox] == [['ann@example.org']]


@pytest.mark.django_db
def test_pass_counts_the_held_tickets_under_the_lock(event, quota, monkeypatch):
    event.settings.preregistration_reserve = 8
    [ann] = sign_up(event, 'ann@example.org')
    locked = pass_.lock_objects

    def lock(objects, **kwargs):
        # Another pass's links hold the whole cap by the time this one has the lock.
        with scopes_disabled():
            held = Voucher.objects.create(event=event, quota=quota, tag=TAG, max_usages=8, block_quota=True)
            Preregistration.objects.create(event=event, email='other@example.org', voucher=held, sent=AT)
        return locked(objects, **kwargs)

    monkeypatch.setattr(pass_, 'lock_objects', lock)
    pass_.send_links(event, AT)
    assert not fresh(ann).voucher.block_quota


@pytest.mark.django_db
def test_failure_on_one_signup_leaves_it_for_the_next_pass(event, quota, monkeypatch):
    a, b, c = sign_up(event, 'a@example.org', 'b@example.org', 'c@example.org')
    sent = pass_.mail

    def failing(email, *args, **kwargs):
        if email == 'b@example.org':
            raise OSError('mail server down')
        return sent(email, *args, **kwargs)

    monkeypatch.setattr(pass_, 'mail', failing)
    assert pass_.send_links(event, AT) == 2
    assert fresh(b).voucher is None and fresh(b).sent is None
    assert fresh(a).voucher and fresh(c).voucher
    assert len(vouchers(event)) == 2  # b's voucher went with its transaction
    monkeypatch.setattr(pass_, 'mail', sent)
    assert pass_.send_links(event, AT + timedelta(minutes=1)) == 1
    assert fresh(b).voucher is not None


@pytest.mark.django_db
def test_pass_skips_an_event_without_a_sale_start(event, quota):
    event.presale_start = None
    event.save()
    sign_up(event, 'ann@example.org')
    assert pass_.send_links(event, AT) == 0
    assert vouchers(event) == []


@pytest.mark.django_db
def test_pass_skips_an_event_without_its_quota(event, quota):
    sign_up(event, 'ann@example.org')
    with scopes_disabled():
        quota.delete()
    assert pass_.send_links(event, AT) == 0
    assert vouchers(event) == []


@pytest.mark.django_db
def test_opened_is_logged_once_per_sale_start(event, quota):
    assert not pass_.log_opened(event, SALE_START - timedelta(seconds=1))
    assert pass_.log_opened(event, SALE_START)
    assert not pass_.log_opened(event, SALE_START + timedelta(minutes=1))
    moved = SALE_START + timedelta(days=1)
    event.presale_start = moved
    event.save()
    assert not pass_.log_opened(event, moved - timedelta(seconds=1))
    assert pass_.log_opened(event, moved)
    with scopes_disabled():
        entries = LogEntry.objects.filter(event=event, action_type=OPENED).order_by('pk')
        assert [e.parsed_data for e in entries] == [
            {'presale_start': SALE_START.isoformat()}, {'presale_start': moved.isoformat()},
        ]


@pytest.mark.django_db
def test_run_pass_sends_and_logs_the_opening(event, quota):
    sign_up(event, 'ann@example.org')
    pass_.run_pass(SALE_START)
    assert len(djmail.outbox) == 1
    with scopes_disabled():
        assert LogEntry.objects.filter(event=event, action_type=OPENED).count() == 1


@pytest.mark.django_db
def test_failing_event_does_not_stop_the_others(event, other_event, quota, monkeypatch):
    other_event.presale_start = SALE_START
    other_event.save()
    set_up(other_event)
    sign_up(event, 'ann@example.org')
    sign_up(other_event, 'bob@example.org')
    sending = pass_.send_links

    def failing(ev, now_dt, *args):
        if ev.pk == event.pk:
            raise RuntimeError('broken event')
        return sending(ev, now_dt, *args)

    monkeypatch.setattr(pass_, 'send_links', failing)
    pass_.run_pass(AT)
    assert [m.to for m in djmail.outbox] == [['bob@example.org']]


@pytest.mark.django_db
@pytest.mark.parametrize('how', ['disabled', 'not live', 'plugin off'])
def test_disabled_or_inactive_event_is_skipped(event, quota, how):
    if how == 'disabled':
        event.settings.preregistration_enabled = False
    elif how == 'not live':
        event.live = False
    else:
        event.plugins = ''
    event.save()
    sign_up(event, 'ann@example.org')
    pass_.run_pass(AT)
    assert vouchers(event) == [] and djmail.outbox == []


@pytest.mark.django_db
def test_link_page_lists_tickets_with_items_hidden_before_start(client, event, quota):
    event.settings.show_items_outside_presale_period = False
    event.settings.preregistration_links_at = now() - timedelta(hours=1)
    event.presale_start = now() + timedelta(days=1)
    event.save()
    [ann] = sign_up(event, 'ann@example.org')
    pass_.send_links(event, now())
    code = fresh(ann).voucher.code
    base = '/{}/{}/'.format(event.organizer.slug, event.slug)
    page = BeautifulSoup(client.get(base).content.decode(), 'lxml')
    assert page.select_one('article.ticket') is None
    link = BeautifulSoup(client.get(base + 'redeem?voucher=' + code).content.decode(), 'lxml')
    assert link.select_one('article.ticket') is not None
    assert link.select_one('#btn-add-to-cart') is not None


@pytest.mark.django_db
def test_signup_deleted_before_the_lock_is_skipped_quietly(event, quota, monkeypatch, caplog):
    ann, bob = sign_up(event, 'ann@example.org', 'bob@example.org')
    locked = pass_.lock_objects
    calls = []

    def lock(objects, **kwargs):
        if not calls:
            with scopes_disabled():
                Preregistration.objects.filter(pk=bob.pk).delete()
        calls.append(objects)
        return locked(objects, **kwargs)

    monkeypatch.setattr(pass_, 'lock_objects', lock)
    assert pass_.send_links(event, AT) == 1
    assert [m.to for m in djmail.outbox] == [['ann@example.org']]
    assert len(vouchers(event)) == 1
    assert not [r for r in caplog.records if r.levelname == 'ERROR']


@pytest.mark.django_db
def test_a_deleted_voucher_does_not_send_again(event, quota):
    # Deleting a link's voucher revokes the link; it does not send a new one.
    [ann] = sign_up(event, 'ann@example.org')
    pass_.send_links(event, AT)
    with scopes_disabled():
        fresh(ann).voucher.delete()
    assert pass_.send_links(event, AT + timedelta(minutes=1)) == 0
    assert len(djmail.outbox) == 1


@pytest.mark.django_db
def test_link_email_goes_to_no_bcc_address(event, quota):
    event.settings.mail_bcc = 'archive@example.org'
    sign_up(event, 'ann@example.org')
    pass_.send_links(event, AT)
    [m] = djmail.outbox
    assert m.bcc == []


@pytest.mark.django_db
def test_links_go_out_from_an_earlier_sale_start(event, quota):
    # The sale start moved before the link time: sign-up closed then, so the links go out then.
    start = LINKS_AT - timedelta(days=1)
    event.presale_start = start
    event.save()
    sign_up(event, 'ann@example.org')
    assert pass_.send_links(event, start - timedelta(seconds=1)) == 0
    assert pass_.send_links(event, start) == 1


@pytest.mark.django_db
def test_link_after_the_sale_start_holds_nothing_and_says_the_sale_is_open(event, quota):
    event.settings.preregistration_reserve = 8
    [ann] = sign_up(event, 'ann@example.org')
    pass_.send_links(event, SALE_START + timedelta(hours=1))
    assert not fresh(ann).voucher.block_quota
    body = djmail.outbox[0].body
    assert 'The ticket sale for Dummy is open' in body
    assert 'before the sale opens to everyone' not in body


@pytest.mark.django_db
def test_holds_are_released_at_the_sale_start(event, quota):
    event.settings.preregistration_reserve = 4
    [ann] = sign_up(event, 'ann@example.org')
    pass_.send_links(event, AT)
    assert fresh(ann).voucher.block_quota
    assert pass_.release_holds(event, SALE_START - timedelta(seconds=1)) == 0
    assert fresh(ann).voucher.block_quota
    assert pass_.release_holds(event, SALE_START) == 1
    v = fresh(ann).voucher
    assert not v.block_quota and v.valid_until == AT + timedelta(hours=48)
    with scopes_disabled():
        assert LogEntry.objects.filter(action_type='pretix.voucher.changed', object_id=v.pk).count() == 1
    assert pass_.release_holds(event, SALE_START + timedelta(minutes=1)) == 0


@pytest.mark.django_db
def test_run_pass_releases_the_holds(event, quota):
    event.settings.preregistration_reserve = 4
    [ann] = sign_up(event, 'ann@example.org')
    pass_.run_pass(AT)
    pass_.run_pass(SALE_START)
    assert not fresh(ann).voucher.block_quota


@pytest.mark.django_db
def test_cap_counts_holds_whatever_their_quota(event, quota):
    event.settings.preregistration_reserve = 4
    with scopes_disabled():
        before = event.quotas.create(name='Before', size=10)
        held = Voucher.objects.create(event=event, quota=before, tag=TAG, max_usages=4, block_quota=True)
        # A link sent while the setting named the other quota.
        Preregistration.objects.create(event=event, email='old@example.org', voucher=held, sent=AT)
    [ann] = sign_up(event, 'ann@example.org')
    pass_.send_links(event, AT)
    assert not fresh(ann).voucher.block_quota


@pytest.mark.django_db
def test_each_link_counts_from_its_own_time(event, quota, monkeypatch):
    # A long pass: the later links are valid for their full hours too.
    [ann] = sign_up(event, 'ann@example.org')
    later = AT + timedelta(minutes=5)
    monkeypatch.setattr(pass_, 'now', lambda: later)
    pass_.send_links(event, AT)
    s = fresh(ann)
    assert s.sent == later and s.voucher.valid_until == later + timedelta(hours=48)


@pytest.mark.django_db
def test_a_lock_timeout_stops_the_events_sending(event, quota, monkeypatch, caplog):
    sign_up(event, 'ann@example.org', 'bob@example.org')
    calls = []

    def busy(objects, **kwargs):
        calls.append(objects)
        raise LockTimeoutException()

    monkeypatch.setattr(pass_, 'lock_objects', busy)
    assert pass_.send_links(event, AT) == 0
    assert len(calls) == 1
    assert len([r for r in caplog.records if r.levelname == 'WARNING']) == 1
    assert not [r for r in caplog.records if r.levelname == 'ERROR']


@pytest.mark.django_db
def test_links_sent_by_the_signups_sent_time(event, quota):
    # A pass stopped before its log entry has still sent links.
    [ann] = sign_up(event, 'ann@example.org')
    assert not links_sent(event)
    with scopes_disabled():
        Preregistration.objects.filter(pk=ann.pk).update(sent=AT)
    assert links_sent(event)


@pytest.mark.django_db
def test_run_pass_reports_nothing_when_all_is_well(event, quota):
    sign_up(event, 'ann@example.org')
    assert pass_.run_pass(AT) == []


@pytest.mark.django_db
def test_run_pass_reports_signups_pending_ten_minutes_after_the_link_time(event, quota):
    sign_up(event, 'ann@example.org')
    with scopes_disabled():
        quota.delete()
    assert pass_.run_pass(LINKS_AT + timedelta(minutes=9)) == []
    [problem] = pass_.run_pass(LINKS_AT + timedelta(minutes=10))
    assert 'dummy' in problem and '1 sign-up' in problem


@pytest.mark.django_db
def test_run_pass_reports_a_failing_event(event, quota, monkeypatch):
    def failing(ev, now_dt, *args):
        raise RuntimeError('broken event')

    monkeypatch.setattr(pass_, 'send_links', failing)
    [problem] = pass_.run_pass(AT)
    assert 'dummy' in problem and 'broken event' in problem


@pytest.mark.django_db
def test_command_runs_the_pass(monkeypatch):
    calls = []
    monkeypatch.setattr(pass_, 'run_pass', lambda: calls.append(1) or [])
    call_command('preregistration_pass')
    assert calls == [1]


@pytest.mark.django_db
def test_command_fails_on_a_problem(monkeypatch):
    # A failing unit is how the host alerts.
    monkeypatch.setattr(pass_, 'run_pass', lambda: ['dummy/dummy: 1 sign-up without a link'])
    with pytest.raises(CommandError, match='1 sign-up without a link'):
        call_command('preregistration_pass')


def test_pass_is_not_on_pretixs_periodic_task():
    # Its own timer runs it; runperiodic would swallow its failures.
    assert not any(key[0] == 'preregistration_pass' for key, *_ in periodic_task.receivers)


@pytest.mark.django_db
def test_run_pass_reports_failed_sends_without_the_address(event, quota, monkeypatch):
    sign_up(event, 'ann@example.org', 'bob@example.org')

    def failing(email, *args, **kwargs):
        raise OSError('refused for ' + email)

    monkeypatch.setattr(pass_, 'mail', failing)
    [problem] = pass_.run_pass(AT)
    assert problem == ('dummy/dummy: 2 link(s) failed to send (OSError), see the log; '
                       'to stop this report, switch preregistration off')


@pytest.mark.django_db
def test_run_pass_reports_an_event_that_is_not_live(event, quota):
    [ann] = sign_up(event, 'ann@example.org')
    event.live = False
    event.save()
    assert pass_.run_pass(LINKS_AT + timedelta(minutes=9)) == []
    [problem] = pass_.run_pass(LINKS_AT + timedelta(minutes=10))
    assert problem.startswith('dummy/dummy: 1 sign-up(s) without a link') and 'the event is not live' in problem
    assert fresh(ann).sent is None


@pytest.mark.django_db
def test_run_pass_reports_nothing_with_preregistration_switched_off(event, quota):
    sign_up(event, 'ann@example.org')
    event.settings.preregistration_enabled = False
    assert pass_.run_pass(LINKS_AT + timedelta(minutes=10)) == []


@pytest.mark.django_db
def test_pending_alert_says_how_to_clear_it_and_ends_with_the_sale(event, quota):
    sign_up(event, 'ann@example.org')
    with scopes_disabled():
        quota.delete()
    [problem] = pass_.run_pass(LINKS_AT + timedelta(minutes=10))
    assert problem.endswith('to stop this report, switch preregistration off')
    event.presale_end = SALE_START + timedelta(days=1)
    event.save()
    assert pass_.run_pass(SALE_START + timedelta(days=1, seconds=1)) == []


@pytest.mark.django_db
def test_a_pass_stopped_part_way_logs_what_it_sent(event, quota, monkeypatch):
    sign_up(event, 'ann@example.org', 'bob@example.org')
    sent = pass_.mail

    def stopped(email, *args, **kwargs):
        if email == 'bob@example.org':
            raise KeyboardInterrupt()
        return sent(email, *args, **kwargs)

    monkeypatch.setattr(pass_, 'mail', stopped)
    with pytest.raises(KeyboardInterrupt):
        pass_.send_links(event, AT)
    with scopes_disabled():
        [entry] = LogEntry.objects.filter(action_type=SENT)
    assert entry.parsed_data == {'count': 1}


@pytest.mark.django_db
def test_release_keeps_hand_made_vouchers_with_the_tag(event, quota):
    with scopes_disabled():
        own = Voucher.objects.create(event=event, quota=quota, tag=TAG, max_usages=2, block_quota=True)
    with scopes_disabled():
        assert pass_._reserved(event) == 0
    assert pass_.release_holds(event, SALE_START) == 0
    own.refresh_from_db()
    assert own.block_quota


@pytest.mark.django_db
def test_a_release_and_its_log_entry_go_together(event, quota, monkeypatch):
    event.settings.preregistration_reserve = 4
    [ann] = sign_up(event, 'ann@example.org')
    pass_.send_links(event, AT)

    def broken(self, *args, **kwargs):
        raise RuntimeError('log failed')

    monkeypatch.setattr(Voucher, 'log_action', broken)
    with pytest.raises(RuntimeError):
        pass_.release_holds(event, SALE_START)
    assert fresh(ann).voucher.block_quota


@pytest.mark.parametrize('text', [TEXT, TEXT_RESERVED, TEXT_OPEN])
def test_default_texts_pass_the_settings_validators_in_every_language(text):
    field = PreregistrationSettingsForm.base_fields['preregistration_text']
    [placeholders] = [v for v in field.validators if v is not require_link]
    assert set(text.data) == {'en', 'nl', 'nl-informal', 'de', 'de-informal'}
    for lang, value in text.data.items():
        placeholders(value)
        require_link(value)
        assert all(p in value for p in ('{event}', '{url}', '{code}', '{tickets}', '{duration}')), lang


def test_help_texts_stay_translatable():
    from django.utils.functional import Promise
    for name, field in PreregistrationSettingsForm.base_fields.items():
        assert not field.help_text or isinstance(field.help_text, Promise), name


@pytest.mark.django_db
def test_deleting_a_signup_releases_its_hold(event, quota):
    # Its link keeps working, but holds nothing: neither the cap nor the
    # release at the sale start would find it without its sign-up.
    event.settings.preregistration_reserve = 4
    ann, bob = sign_up(event, 'ann@example.org', 'bob@example.org')
    pass_.send_links(event, AT)
    with scopes_disabled():
        ann_voucher, bob_voucher = fresh(ann).voucher, fresh(bob).voucher
        assert ann_voucher.block_quota and not bob_voucher.block_quota
        Preregistration.objects.filter(pk=ann.pk).delete()
        ann_voucher.refresh_from_db()
        assert not ann_voucher.block_quota
        assert LogEntry.objects.filter(action_type='pretix.voucher.changed', object_id=ann_voucher.pk).exists()
    [carl] = sign_up(event, 'carl@example.org')
    pass_.send_links(event, AT)
    assert fresh(carl).voucher.block_quota  # the room the deleted one held


@pytest.mark.django_db
def test_no_links_and_no_report_after_the_sale_end(event, quota):
    sign_up(event, 'ann@example.org')
    event.presale_end = SALE_START + timedelta(days=1)
    event.save()
    after = event.presale_end + timedelta(days=30)
    assert pass_.run_pass(after) == []
    assert not djmail.outbox


@pytest.mark.django_db
def test_without_a_sale_end_the_pass_ends_when_pretix_closes_the_shop(event, quota):
    # pretix's own end without a sale end: the event's end, or the end of its
    # first day. Nothing is sent or reported after it.
    [ann] = sign_up(event, 'ann@example.org')
    event.date_from = LINKS_AT + timedelta(hours=1)
    event.save()
    with scopes_disabled():
        quota.delete()
    [problem] = pass_.run_pass(LINKS_AT + timedelta(minutes=10))
    assert '1 sign-up(s) without a link' in problem
    next_day = datetime(2030, 1, 9, 0, 0, 1, tzinfo=timezone.utc)
    assert pass_.run_pass(next_day) == []
    new_quota = set_up(event)
    assert new_quota and pass_.run_pass(next_day) == []
    assert fresh(ann).sent is None and not djmail.outbox


@pytest.mark.django_db
def test_a_failing_send_gives_one_line(event, quota, monkeypatch):
    sign_up(event, 'ann@example.org')

    def failing(*args, **kwargs):
        raise OSError('refused')

    monkeypatch.setattr(pass_, 'mail', failing)
    [problem] = pass_.run_pass(LINKS_AT + timedelta(minutes=10))
    assert 'failed to send' in problem


@pytest.mark.django_db
def test_the_report_names_a_missing_quota(event, quota):
    sign_up(event, 'ann@example.org')
    with scopes_disabled():
        quota.delete()
    [problem] = pass_.run_pass(LINKS_AT + timedelta(minutes=10))
    assert ', no quota is set;' in problem


@pytest.mark.django_db
def test_switching_off_still_releases_the_holds_at_the_sale_start(event, quota):
    # Switching off is the reports' advice: the holds it leaves still end.
    event.settings.preregistration_reserve = 4
    [ann] = sign_up(event, 'ann@example.org')
    pass_.run_pass(AT)
    assert fresh(ann).voucher.block_quota
    event.settings.preregistration_enabled = False
    assert pass_.run_pass(SALE_START) == []
    assert not fresh(ann).voucher.block_quota


@pytest.mark.django_db
def test_deleting_a_signup_read_before_its_link_releases_the_hold(event, quota):
    # The object in hand has no voucher yet: the hold is found in the database.
    event.settings.preregistration_reserve = 4
    [ann] = sign_up(event, 'ann@example.org')
    pass_.send_links(event, AT)
    with scopes_disabled():
        voucher = fresh(ann).voucher
        ann.delete()
        voucher.refresh_from_db()
        assert not voucher.block_quota


@pytest.mark.django_db
def test_deleting_the_event_logs_no_release(event, quota):
    # The event's own deletion takes the vouchers with it: nothing to release.
    event.settings.preregistration_reserve = 4
    sign_up(event, 'ann@example.org')
    pass_.send_links(event, AT)
    with scopes_disabled():
        before = LogEntry.objects.filter(action_type='pretix.voucher.changed').count()
        # pretix's own deletion: the event's objects, then the event, which
        # takes the sign-ups with it.
        event.delete_sub_objects()
        event.delete()
        assert LogEntry.objects.filter(action_type='pretix.voucher.changed').count() == before


@pytest.mark.django_db
def test_a_busy_shop_is_named_in_the_report(event, quota, monkeypatch):
    sign_up(event, 'ann@example.org')

    def busy(*args):
        raise LockTimeoutException()

    monkeypatch.setattr(pass_, '_send_one', busy)
    [problem] = pass_.run_pass(LINKS_AT + timedelta(minutes=10))
    assert '1 sign-up(s) without a link' in problem and ', the shop was too busy to send' in problem


@pytest.mark.django_db
def test_an_event_series_gets_no_links(event, quota):
    sign_up(event, 'ann@example.org')
    event.has_subevents = True
    event.save()
    assert pass_.run_pass(LINKS_AT + timedelta(minutes=10)) == []
    assert not djmail.outbox


@pytest.mark.django_db
def test_an_event_without_a_sale_start_is_reported_until_its_date(event, quota):
    sign_up(event, 'ann@example.org')
    event.presale_start = None
    event.save()
    assert pass_.run_pass(LINKS_AT)
    assert pass_.run_pass(event.date_from + timedelta(days=1)) == []


@pytest.mark.django_db
def test_the_report_names_an_event_without_a_sale_start(event, quota):
    sign_up(event, 'ann@example.org')
    event.presale_start = None
    event.save()
    [problem] = pass_.run_pass(LINKS_AT + timedelta(minutes=10))
    assert problem == ('dummy/dummy: 1 sign-up(s) waiting, but the event has no sale start or link time; '
                       'to stop this report, set both or switch preregistration off')


@pytest.mark.django_db
def test_the_count_log_does_not_hide_what_stopped_the_pass(event, quota, monkeypatch):
    class Stop(BaseException):
        pass

    sign_up(event, 'ann@example.org', 'bob@example.org')
    calls = []

    def send_one(*args):
        calls.append(1)
        if len(calls) > 1:
            raise Stop()
        return True

    def broken(*args, **kwargs):
        raise RuntimeError('log failed')

    monkeypatch.setattr(pass_, '_send_one', send_one)
    monkeypatch.setattr(type(event), 'log_action', broken)
    with pytest.raises(Stop):
        pass_.send_links(event, AT)


@pytest.mark.django_db
def test_default_subject_passes_the_settings_validator_in_every_language():
    field = PreregistrationSettingsForm.base_fields['preregistration_subject']
    assert set(SUBJECT.data) == {'en', 'nl', 'nl-informal', 'de', 'de-informal'}
    for lang, value in SUBJECT.data.items():
        for validate in field.validators:
            validate(value)
        assert '{event}' in value, lang


def test_the_hold_texts_help_says_a_saved_text_keeps_its_words():
    help_text = str(PreregistrationSettingsForm.base_fields['preregistration_text_reserved'].help_text)
    assert 'A text saved earlier keeps its own wording' in help_text
