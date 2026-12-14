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
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from django.db import connection
from django_scopes import scopes_disabled

from pretix.plugins.preregistration import pass_
from pretix.plugins.preregistration.models import Preregistration

LINKS_AT = datetime(2030, 1, 8, 15, 0, tzinfo=timezone.utc)

# How long the first pass holds its lock, after it has the lock.
HOLD = 1.5


@pytest.mark.django_db(transaction=True)
def test_a_second_pass_waits_for_the_first_and_skips(event, quota, monkeypatch):
    """Two passes send the same sign-up on two connections: the second waits
    on the quota's lock until the first commits, then reads the sign-up as
    sent and sends nothing (the lock on PostgreSQL, not a patched one)."""
    event.presale_start = LINKS_AT + timedelta(days=2)
    event.save()
    event.settings.preregistration_enabled = True
    event.settings.preregistration_links_at = LINKS_AT
    event.settings.preregistration_quota = quota.pk
    with scopes_disabled():
        signup = Preregistration.objects.create(event=event, email='first@example.org', locale='en')

    holding = threading.Event()
    sent = []

    def slow_mail(to, *args, **kwargs):
        # The first pass is inside its transaction, holding the lock.
        sent.append(to)
        holding.set()
        time.sleep(HOLD)

    monkeypatch.setattr(pass_, 'mail', slow_mail)
    results = {}

    def run(name):
        try:
            with scopes_disabled():
                results[name] = pass_._send_one(event, quota, signup.pk, LINKS_AT + timedelta(minutes=1))
            results[name + '_done'] = time.monotonic()
        finally:
            connection.close()

    first = threading.Thread(target=run, args=('first',))
    first.start()
    assert holding.wait(30), 'the first pass never reached its email'
    started = time.monotonic()
    second = threading.Thread(target=run, args=('second',))
    second.start()
    first.join(30)
    second.join(30)

    assert (results['first'], results['second']) == (True, False)
    # The second waited for the first's commit: it could not finish before the hold ended.
    assert results['second_done'] - started >= HOLD - 0.2
    assert sent == ['first@example.org']
    with scopes_disabled():
        assert Preregistration.objects.get(pk=signup.pk).voucher.tag == pass_.TAG
        assert event.vouchers.count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_passes_hold_no_more_than_the_cap(event, quota, monkeypatch):
    """Two passes send two different sign-ups (so no row lock orders them),
    with room in the cap for one link's tickets: the quota's lock makes the
    second count the first's hold, so only one link holds tickets."""
    event.presale_start = LINKS_AT + timedelta(days=2)
    event.save()
    event.settings.preregistration_enabled = True
    event.settings.preregistration_links_at = LINKS_AT
    event.settings.preregistration_quota = quota.pk
    event.settings.preregistration_uses = 4
    event.settings.preregistration_reserve = 4
    with scopes_disabled():
        ann = Preregistration.objects.create(event=event, email='ann@example.org', locale='en')
        bob = Preregistration.objects.create(event=event, email='bob@example.org', locale='en')

    holding = threading.Event()

    def slow_mail(to, *args, **kwargs):
        if to == 'ann@example.org':
            holding.set()
            time.sleep(HOLD)

    monkeypatch.setattr(pass_, 'mail', slow_mail)
    errors = []

    def run(pk):
        try:
            with scopes_disabled():
                pass_._send_one(event, quota, pk, LINKS_AT + timedelta(minutes=1))
        except Exception as e:
            # Reported below with its cause, not as a missing voucher.
            errors.append(e)
        finally:
            connection.close()

    first = threading.Thread(target=run, args=(ann.pk,))
    first.start()
    assert holding.wait(30), 'the first pass never reached its email'
    second = threading.Thread(target=run, args=(bob.pk,))
    second.start()
    first.join(30)
    second.join(30)
    assert not first.is_alive() and not second.is_alive(), 'a pass did not finish'
    assert errors == []

    with scopes_disabled():
        held = {s.email: s.voucher.block_quota for s in Preregistration.objects.select_related('voucher')}
    assert held == {'ann@example.org': True, 'bob@example.org': False}
