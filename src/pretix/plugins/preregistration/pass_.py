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
from django.utils.translation import ngettext
from django_scopes import scope, scopes_disabled
from i18nfield.strings import LazyI18nString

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

STOP = 'to stop this report, switch preregistration off'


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
        # Inside the transaction: pretix queues the email when it commits, and
        # a failure here leaves the sign-up without a link for the next pass.
        signup.mail = link_mail(event, signup, voucher, is_open, hours)
        signup.save(update_fields=['voucher', 'sent', 'mail'])
    return True


def _text_language(text, locale):
    """The language of ``text`` that pretix's email for ``locale`` uses
    (LazyI18nString.localize's choice), so the words the plugin fills in are
    in the email's language: an English text for a Dutch sign-up reads
    "1 hour", not "1 uur"."""
    data = getattr(text, 'data', None)
    if not isinstance(data, dict):
        return locale
    return LazyI18nString({k: k for k, v in data.items() if v}).localize(locale) or locale


def link_mail(event, signup, voucher, is_open, hours, uses=None):
    """Queues the email with a sign-up's link, the text after the moment and
    whether the link holds tickets, and returns pretix's outgoing mail, or None
    when pretix sends nothing (an address it cannot use). ``hours``: how long
    the link is valid from now; ``uses``: the tickets it can still buy (by
    default all its uses)."""
    uses = voucher.max_usages if uses is None else uses
    text = setting(event, 'text_open' if is_open else 'text_reserved' if voucher.block_quota else 'text')
    with language(signup.locale, event.settings.region):
        context = {
            'event': str(event.name),
            'url': eventreverse_absolute(event, 'presale:event.redeem') + '?voucher=' + voucher.code,
            'code': voucher.code,
            'uses': str(uses),
            'hours': str(hours),
        }
    # "4 tickets" and "1 hour" in the text's language; {uses} and {hours} are
    # the bare numbers.
    with language(_text_language(text, signup.locale), event.settings.region):
        context['tickets'] = ngettext('{uses} ticket', '{uses} tickets', uses).format(uses=uses)
        context['duration'] = ngettext('{hours} hour', '{hours} hours', hours).format(hours=hours)
    # Sensitive: the link is a bearer link, so no BCC copy and no body in the log.
    return mail(
        signup.email, setting(event, 'subject'), text,
        context, event=event, locale=signup.locale, sensitive=True,
    )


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


def _closed(event, now_dt):
    """Whether pretix's shop has closed (Event.presale_has_ended, at
    ``now_dt``): after the sale end; without one, after the event's end or the
    end of its first day. A link is of no more use then, so the pass sends and
    reports nothing."""
    if event.presale_end:
        return now_dt > event.presale_end
    if event.date_to:
        return now_dt > event.date_to
    return now_dt.astimezone(event.timezone).date() > event.date_from.astimezone(event.timezone).date()


def _send_links(event, now_dt, failures):
    start = send_from(event)
    quota = _quota(event)
    if start is None or now_dt < start or _closed(event, now_dt) or quota is None:
        return 0
    sent = 0
    try:
        for pk in list(_pending(event).order_by('created', 'pk').values_list('pk', flat=True)):
            try:
                sent += _send_one(event, quota, pk, now_dt)
            except LockTimeoutException as e:
                # The shop is busy: the next pass carries on, rather than waiting
                # out the lock for each sign-up in turn. Not a failed send: the
                # report names it only if sign-ups stay without a link.
                logger.warning('Preregistration: event %s is busy, the next pass carries on', event.pk)
                failures.append(e)
                break
            except Exception as e:
                # One sign-up's failure does not hold up the others; it has no
                # link, so the next pass tries again.
                logger.exception('Preregistration: the link for sign-up %s failed', pk)
                failures.append(e)
    finally:
        # Also when the pass is stopped part-way: the links it sent are counted.
        # A failure here is logged, so it does not hide what stopped the pass.
        if sent:
            try:
                event.log_action(SENT, data={'count': sent})
            except Exception:
                logger.exception('Preregistration: logging %s sent link(s) for event %s failed', sent, event.pk)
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
    until the shop closes (:func:`_closed`)."""
    start = send_from(event)
    if start is None or now_dt < start + PENDING_ALERT or _closed(event, now_dt):
        return 0
    return _pending(event).count()


def _report(event, name, now_dt, failures):
    """The event's problem line, if any. A failed send gives its own line
    only: its sign-ups are without a link for that reason. A busy shop
    (a lock timeout) is no failed send: it is named in the line for sign-ups
    still without a link."""
    busy = any(isinstance(e, LockTimeoutException) for e in failures)
    failures = [e for e in failures if not isinstance(e, LockTimeoutException)]
    if failures:
        # The exception's type only: its message may hold an address.
        return '{}: {} link(s) failed to send ({}), see the log; {}'.format(
            name, len(failures), ', '.join(sorted({type(e).__name__ for e in failures})), STOP)
    with scope(organizer=event.organizer):
        if send_from(event) is None:
            # Enabled with sign-ups, but no sale start or link time: no link would
            # ever go out. Until the shop closes, as for the other lines.
            if _closed(event, now_dt):
                return None
            waiting = _pending(event).count()
            if waiting:
                return ('{}: {} sign-up(s) waiting, but the event has no sale start or link time; '
                        'to stop this report, set both or switch preregistration off').format(name, waiting)
            return None
        late = _pending_late(event, now_dt)
        if not late:
            return None
        causes = ''.join([
            '' if event.live else ', the event is not live',
            '' if _quota(event) else ', no quota is set',
            ', the shop was too busy to send' if busy else '',
        ])
        return '{}: {} sign-up(s) without a link {} minutes after the sending began{}; {}'.format(
            name, late, int(PENDING_ALERT.total_seconds() // 60), causes, STOP)


def run_pass(now_dt=None):
    """The pass over every event with the plugin on and preregistration
    enabled: a live event's links are sent, and for any of them a problem is
    reported (:func:`_report`). One event's failure does not stop the others.
    Returns the problems, at most one line per event, for the command to report."""
    now_dt = now_dt or now()
    with scopes_disabled():
        events = list(Event.objects.filter(plugins__contains=PLUGIN).select_related('organizer'))
    problems = []
    for event in events:
        if PLUGIN not in event.get_plugins():
            continue
        # An event series has no sign-up (phase is "off"), so no links.
        active = setting(event, 'enabled') and not event.has_subevents
        name = '{}/{}'.format(event.organizer.slug, event.slug)
        try:
            failures = []
            if event.live and active:
                send_links(event, now_dt, failures)
                log_opened(event, now_dt)
            # Switched off too: switching off is the reports' advice, and the
            # holds it leaves still end at the sale start.
            release_holds(event, now_dt)
            problem = _report(event, name, now_dt, failures) if active else None
            if problem:
                problems.append(problem)
        except Exception as e:
            logger.exception('Preregistration: the pass for event %s failed', event.pk)
            problems.append('{}: the pass failed: {}'.format(name, e))
    return problems
