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
"""The pass: from the link time (or an earlier sale start) on, each sign-up
gets its personal link; once the sale start has passed, the links' holds are
released and the opening is logged. The command `preregistration_pass` runs
it every minute, on its own timer."""
import logging
from datetime import timedelta

from django.db import transaction
from django.db.models import Sum
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from pretix.base.i18n import language
from pretix.base.models import Event, Voucher
from pretix.base.services.locking import LockTimeoutException, lock_objects
from pretix.base.services.mail import mail
from pretix.multidomain.urlreverse import eventreverse_absolute

from .apps import PreregistrationApp
from .models import Preregistration
from .settings import OPENED, PREFIX, SENT, TAG, send_from, setting

logger = logging.getLogger(__name__)

PLUGIN = PreregistrationApp.name

# Sign-ups still without a link this long after the sending began are a
# problem the command reports, so the host alerts.
PENDING_ALERT = timedelta(minutes=10)


def _quota(event):
    pk = setting(event, 'quota')
    return event.quotas.filter(pk=pk).first() if pk else None


def _holds(event):
    """The links' vouchers that hold tickets: those of a sign-up, not every voucher
    someone gave the tag."""
    return Voucher.objects.filter(event=event, tag=TAG, block_quota=True, preregistration__isnull=False)


def _reserved(event):
    """The tickets the event's links hold so far, whatever their quota."""
    return _holds(event).aggregate(total=Sum('max_usages'))['total'] or 0


def _has_room(quota, count):
    """Whether the quota can still give `count` tickets, held tickets counted."""
    available = quota.availability(count_waitinglist=False)[1]
    return available is None or available >= count


def _send_one(event, quota, pk, now_dt):
    """One sign-up's link, in its own transaction under the quota's lock: the
    voucher, the `sent` time and the email go together or not at all. Returns
    whether it sent."""
    uses, hours, cap = setting(event, 'uses'), setting(event, 'hours'), setting(event, 'reserve')
    # Each link's own time, so the last links of a long pass are valid for
    # their full hours too.
    at = max(now_dt, now())
    is_open = at >= event.presale_start
    with transaction.atomic():
        # The quota: the cap and the room depend on it, and the shop's carts
        # and orders for its products wait on it too, for the send's moment.
        # The event only shared, as the shop takes it.
        lock_objects([quota], shared_lock_objects=[event])
        # Re-read under the lock: another pass may have sent it, or it was deleted.
        signup = Preregistration.objects.select_for_update().filter(pk=pk).first()
        if signup is None or signup.sent:
            return False
        # Counted under the lock, so overlapping passes cannot exceed the cap.
        # After the sale start a link holds nothing: the holds are released then.
        hold = not is_open and _reserved(event) + uses <= cap and _has_room(quota, uses)
        voucher = Voucher.objects.create(
            event=event, quota=quota, max_usages=uses, valid_until=at + timedelta(hours=hours),
            allow_before_presale_start=True, block_quota=hold, tag=TAG,
            # No address here: it stays with the sign-up, so deleting that removes it.
            comment='Preregistration',
        )
        voucher.log_action('pretix.voucher.added', data={
            'quota': quota.pk, 'max_usages': uses, 'valid_until': voucher.valid_until.isoformat(),
            'allow_before_presale_start': True, 'block_quota': hold, 'tag': TAG,
            'source': 'preregistration',
        })
        signup.voucher, signup.sent = voucher, at
        signup.save(update_fields=['voucher', 'sent'])
        with language(signup.locale, event.settings.region):
            context = {
                'event': str(event.name),
                'url': eventreverse_absolute(event, 'presale:event.redeem') + '?voucher=' + voucher.code,
                'code': voucher.code,
                'uses': str(uses),
                'hours': str(hours),
            }
        text = 'text_open' if is_open else 'text_reserved' if hold else 'text'
        # Inside the transaction: pretix queues the email when it commits, and
        # a failure here leaves the sign-up without a link for the next pass.
        # Sensitive: the link is a bearer link, so no BCC copy and no body in the log.
        mail(
            signup.email, setting(event, 'subject'), setting(event, text),
            context, event=event, locale=signup.locale, sensitive=True,
        )
    return True


def send_links(event, now_dt, failures=None):
    """From the link time, or an earlier sale start, each sign-up without a
    link gets one, oldest first. Sending does not stop at the sale start, so a
    sign-up a pass missed still gets its link. Returns the number sent; each
    failed send's exception goes to ``failures``, when given."""
    with scope(organizer=event.organizer):
        return _send_links(event, now_dt, [] if failures is None else failures)


def _pending(event):
    # Sent is the `sent` time, not the voucher: deleting a voucher revokes the
    # link and sends no new one.
    return Preregistration.objects.filter(event=event, sent__isnull=True)


def _send_links(event, now_dt, failures):
    start = send_from(event)
    quota = _quota(event)
    if start is None or now_dt < start or quota is None:
        return 0
    sent = 0
    try:
        for pk in list(_pending(event).order_by('created', 'pk').values_list('pk', flat=True)):
            try:
                sent += _send_one(event, quota, pk, now_dt)
            except LockTimeoutException:
                # The shop is busy: the next pass carries on, rather than waiting
                # out the lock for each sign-up in turn.
                logger.warning('Preregistration: event %s is busy, the next pass carries on', event.pk)
                break
            except Exception as e:
                # One sign-up's failure does not hold up the others; it has no
                # link, so the next pass tries again.
                logger.exception('Preregistration: the link for sign-up %s failed', pk)
                failures.append(e)
    finally:
        # Also when the pass is stopped part-way: the links it sent are counted.
        if sent:
            event.log_action(SENT, data={'count': sent})
    return sent


def release_holds(event, now_dt):
    """Once the sale start has passed, the links hold no tickets from the
    public sale; they keep working for their hours. Returns the number released."""
    with scope(organizer=event.organizer):
        if not event.presale_start or now_dt < event.presale_start:
            return 0
        released = 0
        for voucher in _holds(event):
            # The release and its log entry go together.
            with transaction.atomic():
                voucher.block_quota = False
                voucher.save(update_fields=['block_quota'])
                voucher.log_action('pretix.voucher.changed', data={
                    'block_quota': False, 'source': 'preregistration',
                })
            released += 1
        return released


def log_opened(event, now_dt):
    """Once the sale start has passed, logs the opening, once per sale start:
    a moved sale start logs again. Returns whether it logged."""
    with scope(organizer=event.organizer):
        return _log_opened(event, now_dt)


def _log_opened(event, now_dt):
    start = event.presale_start
    if not start or now_dt < start or setting(event, 'opened') == start:
        return False
    event.log_action(OPENED, data={'presale_start': start.isoformat()})
    event.settings.set(PREFIX + 'opened', start)
    return True


def _pending_late(event, now_dt):
    """The sign-ups still without a link once the sending has run for a while,
    until the event's sale has ended, when a link could no longer be used."""
    with scope(organizer=event.organizer):
        start = send_from(event)
        if start is None or now_dt < start + PENDING_ALERT:
            return 0
        end = event.presale_end or event.date_to or event.date_from
        if end and now_dt > end:
            return 0
        return _pending(event).count()


def run_pass(now_dt=None):
    """The pass over every event with the plugin on and preregistration
    enabled: a live event's links are sent, and for any of them sign-ups still
    without a link after a while are reported, with an event that is not live
    as the reason. One event's failure does not stop the others. Returns the
    problems, one line per event, for the command to report."""
    now_dt = now_dt or now()
    with scopes_disabled():
        events = list(Event.objects.filter(plugins__contains=PLUGIN).select_related('organizer'))
    problems = []
    minutes = int(PENDING_ALERT.total_seconds() // 60)
    for event in events:
        if PLUGIN not in event.get_plugins() or not setting(event, 'enabled'):
            continue
        name = '{}/{}'.format(event.organizer.slug, event.slug)
        try:
            if event.live:
                failures = []
                send_links(event, now_dt, failures)
                if failures:
                    # The exception's type only: its message may hold an address.
                    problems.append('{}: {} link(s) failed to send ({}), see the log'.format(
                        name, len(failures), ', '.join(sorted({type(e).__name__ for e in failures}))))
                release_holds(event, now_dt)
                log_opened(event, now_dt)
            late = _pending_late(event, now_dt)
            if late:
                problems.append(
                    '{}: {} sign-up(s) without a link {} minutes after the sending began{}; to stop this '
                    'report, delete the sign-ups or switch preregistration off'.format(
                        name, late, minutes, '' if event.live else ', the event is not live'))
        except Exception as e:
            logger.exception('Preregistration: the pass for event %s failed', event.pk)
            problems.append('{}: the pass failed: {}'.format(name, e))
    return problems
