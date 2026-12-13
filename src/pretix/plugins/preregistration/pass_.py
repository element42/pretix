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
"""The pass: from the link time on, each sign-up gets its personal link; once
the sale start has passed, the opening is logged. pretix's periodic task runs
it every minute (tasks.py)."""
import logging
from datetime import timedelta

from django.db import transaction
from django.db.models import Sum
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from pretix.base.i18n import language
from pretix.base.models import Event, Voucher
from pretix.base.services.locking import lock_objects
from pretix.base.services.mail import mail
from pretix.multidomain.urlreverse import eventreverse_absolute

from .models import Preregistration
from .settings import OPENED, PREFIX, SENT, TAG

logger = logging.getLogger(__name__)

PLUGIN = 'pretix.plugins.preregistration'


def _setting(event, name):
    return event.settings.get(PREFIX + name)


def _quota(event):
    pk = event.settings.get(PREFIX + 'quota', as_type=int)
    return event.quotas.filter(pk=pk).first() if pk else None


def _reserved(event, quota):
    """The tickets the event's links hold in the quota so far."""
    total = Voucher.objects.filter(event=event, quota=quota, tag=TAG, block_quota=True).aggregate(
        total=Sum('max_usages'))['total']
    return total or 0


def _has_room(quota, count):
    """Whether the quota can still give `count` tickets, held tickets counted."""
    available = quota.availability(count_waitinglist=False)[1]
    return available is None or available >= count


def _send_one(event, quota, pk, now_dt):
    """One sign-up's link, in its own transaction under the event's lock: the
    voucher, the `sent` time and the email go together or not at all. Returns
    whether it sent."""
    uses = event.settings.get(PREFIX + 'uses', as_type=int)
    hours = event.settings.get(PREFIX + 'hours', as_type=int)
    cap = event.settings.get(PREFIX + 'reserve', as_type=int)
    with transaction.atomic():
        lock_objects([event])
        # Re-read under the lock: another pass may have linked it, or it was deleted.
        signup = Preregistration.objects.select_for_update().filter(pk=pk).first()
        if signup is None or signup.voucher_id:
            return False
        # Counted under the lock, so overlapping passes cannot exceed the cap.
        hold = _reserved(event, quota) + uses <= cap and _has_room(quota, uses)
        voucher = Voucher.objects.create(
            event=event, quota=quota, max_usages=uses, valid_until=now_dt + timedelta(hours=hours),
            allow_before_presale_start=True, block_quota=hold, tag=TAG,
            # No address here: it stays with the sign-up, so deleting that removes it.
            comment='Preregistration',
        )
        voucher.log_action('pretix.voucher.added', data={
            'quota': quota.pk, 'max_usages': uses, 'valid_until': voucher.valid_until.isoformat(),
            'allow_before_presale_start': True, 'block_quota': hold, 'tag': TAG,
            'source': 'preregistration',
        })
        signup.voucher, signup.sent = voucher, now_dt
        signup.save(update_fields=['voucher', 'sent'])
        with language(signup.locale, event.settings.region):
            context = {
                'event': str(event.name),
                'url': eventreverse_absolute(event, 'presale:event.redeem') + '?voucher=' + voucher.code,
                'code': voucher.code,
                'uses': str(uses),
                'hours': str(hours),
            }
        # Inside the transaction: pretix queues the email when it commits, and
        # a failure here leaves the sign-up without a link for the next pass.
        mail(
            signup.email, _setting(event, 'subject'),
            _setting(event, 'text_reserved' if hold else 'text'),
            context, event=event, locale=signup.locale,
        )
    return True


def send_links(event, now_dt):
    """From the link time on, each sign-up without a link gets one, oldest
    first. Sending does not stop at the sale start, so a sign-up a pass missed
    still gets its link. Returns the number of links sent."""
    with scope(organizer=event.organizer):
        return _send_links(event, now_dt)


def _send_links(event, now_dt):
    links_at = _setting(event, 'links_at')
    quota = _quota(event)
    if not event.presale_start or not links_at or now_dt < links_at or quota is None:
        return 0
    pending = Preregistration.objects.filter(event=event, voucher__isnull=True).order_by('created', 'pk')
    sent = 0
    for pk in list(pending.values_list('pk', flat=True)):
        try:
            sent += _send_one(event, quota, pk, now_dt)
        except Exception:
            # One sign-up's failure does not hold up the others; it has no
            # link, so the next pass tries again.
            logger.exception('Preregistration: the link for sign-up %s failed', pk)
    if sent:
        event.log_action(SENT, data={'count': sent})
    return sent


def log_opened(event, now_dt):
    """Once the sale start has passed, logs the opening, once per sale start:
    a moved sale start logs again. Returns whether it logged."""
    with scope(organizer=event.organizer):
        return _log_opened(event, now_dt)


def _log_opened(event, now_dt):
    start = event.presale_start
    if not start or now_dt < start or _setting(event, 'opened') == start:
        return False
    event.log_action(OPENED, data={'presale_start': start.isoformat()})
    event.settings.set(PREFIX + 'opened', start)
    return True


def run_pass(now_dt=None):
    """The pass over every live event with the plugin on and preregistration
    enabled. One event's failure is logged; the others carry on, and the next
    pass tries it again."""
    now_dt = now_dt or now()
    with scopes_disabled():
        events = list(Event.objects.filter(live=True, plugins__contains=PLUGIN).select_related('organizer'))
    for event in events:
        if PLUGIN not in event.get_plugins() or not event.settings.get(PREFIX + 'enabled', as_type=bool):
            continue
        try:
            send_links(event, now_dt)
            log_opened(event, now_dt)
        except Exception:
            logger.exception('Preregistration: the pass for event %s failed', event.pk)
