#
# This file is part of Element42's modified version of pretix (Community Edition).
#
# Copyright (C) 2026 Element42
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
"""Offering a ticket for resale and withdrawing it, and the size of each
resale product's quota.

A resale product's quota holds as many places as there are tickets offered,
plus the sold offers whose buyer's ticket the quota still counts (not
cancelled, its order paid or pending). Every change is made under the
quota's lock, the one the cart takes, and recomputes the size from the
offers. A transaction makes one `lock_objects` call: a receiver that touches
several resale products locks all their quotas at once (`lock_quotas`) and
calls `withdraw` and `sync_quota` with `lock=False`.

Lock order: `offer` takes the quota lock, then the seller's order row.
`OrderChangeManager.commit` takes the order row, then the quotas it grows.
The two meet only when an admin change on the seller's order adds or
changes a position to a resale product while that order's ticket is being
offered; PostgreSQL then ends one with a deadlock error rather than hanging,
and the admin or the seller tries again."""
import logging
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.db import connection, transaction
from django.db.models import Count, Q
from django.utils.formats import date_format
from django.utils.timezone import make_aware, now
from django.utils.translation import gettext_lazy as _
from django_scopes import scopes_disabled

from pretix.base.i18n import language
from pretix.base.models import Event, LogEntry, Order, OrderPosition
from pretix.base.reldate import RelativeDateWrapper
from pretix.base.services.locking import lock_objects
from pretix.base.services.mail import mail
from pretix.base.services.orders import OrderError
from pretix.base.services.tasks import EventTask
from pretix.base.templatetags.money import money_filter
from pretix.base.timemachine import time_machine_now
from pretix.celery_app import app
from pretix.multidomain.urlreverse import eventreverse_absolute

from ..channels import IDENTIFIER as RESALE_CHANNEL
from ..models import ResaleAlert, ResaleOffer
from ..settings import (
    MAIL_ALERT, MAIL_OFFERED, MAIL_WITHDRAWN, resale_item_ids, resale_map,
    window, window_open,
)

logger = logging.getLogger(__name__)

PLUGIN = 'pretix.plugins.resale'
OFFERED = PLUGIN + '.offered'
ALERTED = PLUGIN + '.alerted'

# The block a sold ticket carries; its holder reads "Resold".
BLOCK_SOLD = 'resale_sold'
BLOCK_SOLD_DISPLAY = _('Resold')

# Offers whose buyer's ticket keeps a place in the quota while the quota
# counts it.
HANDED_OVER = (
    ResaleOffer.STATE_SOLD, ResaleOffer.STATE_REFUNDING, ResaleOffer.STATE_REFUNDED,
    ResaleOffer.STATE_REFUND_FAILED,
)

# Offers the periodic steps still have work for.
UNSETTLED = (ResaleOffer.STATE_OFFERED, ResaleOffer.STATE_SOLD, ResaleOffer.STATE_REFUNDING)

# A ticket whose offer mailed a resale product's alerts mails them no second
# time within this time.
ALERT_PAUSE = timedelta(hours=24)

CANNOT_OFFER = _('This ticket cannot be offered for resale.')
NOT_OFFERED = _('This ticket is not offered for resale.')
BUSY = _('Someone is buying this ticket right now, so the offer cannot be withdrawn.')


def resale_item_for(position):
    """The resale product the ticket is sold as, or None."""
    event = position.order.event
    resale_id = resale_map(event).get(position.item_id)
    if resale_id is None:
        return None
    return event.items.filter(pk=resale_id).first()


def resale_events():
    """The events the periodic steps work on: those with an offer not yet
    settled or an order of the resale channel. Not asked of the event's
    plugins, so unticking the plugin leaves no hand-over or refund undone."""
    with scopes_disabled():
        return Event.objects.filter(
            Q(pk__in=ResaleOffer.objects.filter(state__in=UNSETTLED).values('event_id')) |
            Q(pk__in=Order.objects.filter(sales_channel__identifier=RESALE_CHANNEL).values('event_id'))
        )


def resale_product_ids(event):
    """The products whose tickets a resale order takes an offer for: those in
    the event's map and those any offer was ever made as, which the map may
    have lost since a buyer took one into a cart."""
    return resale_item_ids(event) | set(
        ResaleOffer.objects.filter(event=event).order_by().values_list('resale_item_id', flat=True).distinct()
    )


def resale_open(event, now_dt=None):
    """Whether the event has the plugin, resale is on for it and its window
    is open."""
    return PLUGIN in event.get_plugins() and bool(event.settings.resale_enabled) and window_open(
        event, now_dt or now())


def _day_end(event, day):
    return make_aware(datetime.combine(day, time(hour=23, minute=59, second=59)), event.timezone)


def _payments_end(event):
    """When the event's last payment date has passed, or None."""
    if event.has_subevents:
        return None
    last = event.settings.get('payment_term_last', as_type=RelativeDateWrapper)
    return _day_end(event, last.datetime(event).date()) if last else None


def shop_sale_end(event):
    """When pretix's own cart takes no more orders (`shop_sale_open`)."""
    sale = event.presale_end or event.date_to or _day_end(event, event.date_from.astimezone(event.timezone).date())
    payments = _payments_end(event)
    return min(sale, payments) if payments else sale


def shop_sale_open(event):
    """Whether pretix's own cart takes orders now: its presale has started,
    has not ended and the last payment date has not passed (the checks of
    `CartManager._check_presale_dates`)."""
    if event.presale_start and time_machine_now() < event.presale_start:
        return False
    if event.presale_has_ended:
        return False
    payments = _payments_end(event)
    return payments is None or payments >= time_machine_now()


def page_open(event, now_dt=None):
    """Whether the resale page sells: resale is open and never outlasts the
    shop's own sale (the cart refuses every add after it)."""
    return resale_open(event, now_dt) and shop_sale_open(event)


_UNKNOWN = object()


def can_offer(position, now_dt=None, *, latest_offer=_UNKNOWN):
    """Whether the ticket's holder can offer it for resale now: the resale
    page is open, where a buyer would find it, and it is an admission
    ticket, not an add-on, of a type with a resale product (spec, "Who can
    offer"), of an order of the event's own mode, test or real: the page and
    the alerts show an open offer to every visitor. A caller that has read the ticket's latest offer passes it (or
    None) as `latest_offer`, which spares the query for an open one: an open
    offer is always the ticket's latest."""
    if latest_offer is _UNKNOWN:
        offered = ResaleOffer.objects.filter(position=position, state=ResaleOffer.STATE_OFFERED).exists()
    else:
        offered = latest_offer is not None and latest_offer.state == ResaleOffer.STATE_OFFERED
    order = position.order
    event = order.event
    return (
        page_open(event, now_dt) and
        order.status == Order.STATUS_PAID and
        order.testmode == event.testmode and
        not position.canceled and
        position.addon_to_id is None and
        position.item.admission and
        not position.blocked and
        not position.checkins.exists() and
        resale_item_for(position) is not None and
        position.price > event.settings.resale_charge and
        not offered
    )


def _holding(entries, **ids):
    """The data of the log entries that hold the given IDs."""
    for key, pk in ids.items():
        # The data is JSON text, so this only narrows (1 also finds 12).
        entries = entries.filter(data__contains='"%s": %d' % (key, pk))
    return [
        data for data in (entry.parsed_data for entry in entries)
        if all(data.get(key) == pk for key, pk in ids.items())
    ]


def _ticket_data(position):
    """What an offer rests on, kept in its log entry: the refund is made from
    the price, the resale product from the product."""
    return {'price': str(position.price), 'item': position.item_id, 'variation': position.variation_id}


def ticket_changed(offer, position):
    """'product_changed' or 'price_changed' when `position`, the offer's
    ticket as it is now, differs from the one offered (`_ticket_data`), else
    None. An entry without that data is not compared.

    An offer has one such entry, written with it (`offer`). It is read from
    the ticket's order, whose log is indexed; a ticket split off to a new
    order left it on the old one, so only then the event's log is searched."""
    entries = LogEntry.objects.filter(event_id=offer.event_id, action_type=OFFERED)
    on_order = entries.filter(content_type=ContentType.objects.get_for_model(Order), object_id=position.order_id)
    for data in _holding(on_order, offer=offer.pk) or _holding(entries, offer=offer.pk):
        if 'item' in data and (data['item'], data['variation']) != (position.item_id, position.variation_id):
            return 'product_changed'
        if 'price' in data and Decimal(data['price']) != position.price:
            return 'price_changed'
    return None


def unsellable_reason(offer):
    """Why the open offer's ticket can no longer be sold, or None while it
    can. It reads the ticket and its order as `offer` holds them."""
    position = offer.position
    if position.canceled or position.order.status == Order.STATUS_CANCELED:
        return 'cancelled'
    if position.order.status != Order.STATUS_PAID:
        return 'not_paid'
    if position.blocked:
        return 'blocked'
    if position.checkins.exists():
        return 'checked_in'
    return ticket_changed(offer, position)


def _keeps_valid_ticket(offer, reason):
    """Whether the seller of an offer withdrawn for `reason` still holds the
    ticket they had, as the "withdrawn" email tells them. Not one the
    organiser blocked, nor one of an order that expired."""
    if reason == 'not_paid' and offer.position.order.status != Order.STATUS_PENDING:
        return False
    return reason in ('not_paid', 'price_changed', 'product_changed') and not offer.position.blocked


def _quotas(resale_item):
    return list(resale_item.quotas.all())


def lock_quotas(resale_items, event):
    """Takes the quota locks of all the resale products as the cart takes
    them: the transaction's one `lock_objects` call, which sorts them."""
    quotas = {q.pk: q for item in resale_items for q in _quotas(item)}
    lock_objects(list(quotas.values()), shared_lock_objects=[event])


def lock_quota(resale_item):
    """Takes the resale product's quota lock. Returns the quotas."""
    lock_quotas([resale_item], resale_item.event)
    return _quotas(resale_item)


def quota_size(resale_item):
    """The size the resale product's quota should have (calls made, "The
    quota's size")."""
    offers = ResaleOffer.objects.filter(resale_item=resale_item)
    offered = offers.filter(state=ResaleOffer.STATE_OFFERED).count()
    held = offers.filter(
        state__in=HANDED_OVER,
        buyer_position__isnull=False,
        buyer_position__item=resale_item,
        buyer_position__canceled=False,
        buyer_position__order__status__in=(Order.STATUS_PAID, Order.STATUS_PENDING),
    ).count()
    return offered + held


def _resize(resale_item, quotas):
    size = quota_size(resale_item)
    for quota in quotas:
        quota.refresh_from_db(fields=['size'])
        if quota.size != size:
            quota.size = size
            quota.save(update_fields=['size'])


def sync_quota(resale_item, *, lock=True):
    """Sizes the resale product's quota by its offers. With `lock` (the
    default) it takes the quota's lock in a transaction of its own; without,
    the caller holds it already (`lock_quotas`)."""
    with transaction.atomic():
        quotas = lock_quota(resale_item) if lock else _quotas(resale_item)
        _resize(resale_item, quotas)


def _free_places(quotas):
    """The places of the quotas no cart or order holds, or None without a
    limit."""
    free = None
    for quota in quotas:
        _state, available = quota.availability(count_waitinglist=False)
        if available is not None:
            free = available if free is None else min(free, available)
    return free


def free_count(resale_item):
    """How many places of the resale product no cart or order holds: its
    quota's availability (calls made, "The quota's size"), none without a
    quota."""
    free = _free_places(_quotas(resale_item))
    return 0 if free is None else max(free, 0)


def ticket_label(position):
    label = str(position.item.name)
    if position.variation_id:
        label += ' – {}'.format(position.variation)
    if position.attendee_name:
        label += ' ({})'.format(position.attendee_name)
    return label


def _send(offer, mail_texts):
    """Emails the seller (the order's address) one of the plugin's fixed
    texts, in the order's language."""
    position = offer.position
    order = position.order
    event = order.event
    subject, text = mail_texts
    with language(order.locale, event.settings.region):
        context = {
            'event': event.name,
            'code': order.code,
            'ticket': ticket_label(position),
            'refund_amount': money_filter(offer.refund_amount, event.currency),
            'refund_days': event.settings.resale_grace_days,
            'refund_date': date_format(offer.refund_due.astimezone(event.timezone), 'SHORT_DATE_FORMAT')
            if offer.refund_due else '',
            'url': eventreverse_absolute(event, 'presale:event.order', kwargs={
                'order': order.code, 'secret': order.secret,
            }),
        }
        order.send_mail(subject, text, context)


def _log_data(offer, **extra):
    data = {
        'offer': offer.pk,
        'position': offer.position_id,
        'positionid': offer.position.positionid,
        'resale_item': offer.resale_item_id,
        'refund_amount': str(offer.refund_amount),
    }
    data.update(extra)
    return data


def offer(position, *, user=None, auth=None):
    """Offers the ticket for resale: its refund is its price minus the
    resale charge, the resale product's quota grows by one, and the seller
    gets the "offered" email. The alerts hear of it (`notify_alerts`). Raises
    OrderError when `can_offer` is false."""
    resale_item = resale_item_for(position)
    if resale_item is None:
        raise OrderError(CANNOT_OFFER)
    with transaction.atomic():
        quotas = lock_quota(resale_item)
        # The order's row too: a cancellation of the whole order changes only
        # the order and tells the plugin after its commit, so the offer waits
        # for it (and sees the order cancelled) or it waits for the offer
        # (and its receiver sees the offer).
        of = ('self', 'order') if connection.features.has_select_for_update_of else ()
        position = OrderPosition.objects.select_for_update(of=of).select_related(
            'order', 'order__event', 'item',
        ).get(pk=position.pk)
        if not can_offer(position):
            raise OrderError(CANNOT_OFFER)
        event = position.order.event
        new = ResaleOffer.objects.create(
            event=event, position=position, resale_item=resale_item,
            refund_amount=position.price - event.settings.resale_charge,
        )
        _resize(resale_item, quotas)
        position.order.log_action(OFFERED, data=_log_data(new, **_ticket_data(position)), user=user, auth=auth)
        _send(new, MAIL_OFFERED)
        event_id, item_id, order_id, position_id = event.pk, resale_item.pk, position.order_id, position.pk
        transaction.on_commit(lambda: notify_alerts.apply_async(
            args=(event_id, item_id, order_id, position_id),
        ))
    return new


def withdraw(offer, *, forced=False, lock=True, user=None, auth=None):
    """Takes the ticket off offer and the resale product's quota down by one.
    Unless `forced`, it is refused while no place of the quota is free, as a
    buyer's cart or unpaid order holds the offer, and the seller gets the
    "withdrawn" email. A forced withdraw logs why the ticket cannot be sold,
    sends that email only when a change of the order did it and the seller
    keeps the ticket (`_keeps_valid_ticket`; not for a check-in, a
    cancellation or a block), and does nothing to an offer no longer
    offered. Without `lock`, the caller holds the quota's lock already
    (`lock_quotas`)."""
    with transaction.atomic():
        quotas = lock_quota(offer.resale_item) if lock else _quotas(offer.resale_item)
        offer = ResaleOffer.objects.select_for_update().select_related(
            'position', 'position__order', 'position__order__event', 'resale_item',
        ).get(pk=offer.pk)
        if offer.state != ResaleOffer.STATE_OFFERED:
            if forced:
                return
            raise OrderError(NOT_OFFERED)
        if not forced:
            free = _free_places(quotas)
            if free is not None and free < 1:
                raise OrderError(BUSY)
        offer.state = ResaleOffer.STATE_WITHDRAWN
        offer.save(update_fields=['state'])
        _resize(offer.resale_item, quotas)
        data = _log_data(offer, forced=forced)
        reason = unsellable_reason(offer) if forced else None
        if forced:
            data['reason'] = reason
        offer.position.order.log_action('pretix.plugins.resale.withdrawn', data=data, user=user, auth=auth)
        if not forced or _keeps_valid_ticket(offer, reason):
            _send(offer, MAIL_WITHDRAWN)


def withdraw_unsellable(pks=None):
    """Withdraws the open offers whose ticket can no longer be sold, among
    those with the IDs `pks`, else all: what a signal did not tell the plugin
    (a payment refunded in the control panel) or a receiver failed to do.
    Each in a transaction of its own, checked again under the quota's lock. A
    failure is left to the next periodic run."""
    with scopes_disabled():
        found = ResaleOffer.objects.filter(state=ResaleOffer.STATE_OFFERED).select_related(
            'position__order__event', 'resale_item',
        )
        if pks is not None:
            found = found.filter(pk__in=pks)
        for candidate in list(found):
            if unsellable_reason(candidate) is None:
                continue
            try:
                with transaction.atomic():
                    lock_quota(candidate.resale_item)
                    current = found.filter(pk=candidate.pk).first()
                    if current is not None and unsellable_reason(current) is not None:
                        withdraw(current, forced=True, lock=False)
            except Exception:
                logger.exception('Could not withdraw the resale offer %s, whose ticket cannot be sold', candidate.pk)


def delete_ended_alerts(now_dt):
    """Deletes the alerts of each event whose resale window has ended (the
    end the page uses) and that is over itself: a window that ended early may
    be opened again. An event series is over when no date of it is left."""
    with scopes_disabled():
        for event in Event.objects.filter(pk__in=ResaleAlert.objects.order_by().values('event_id')):
            if now_dt < max(window(event)[1], event.date_to or event.date_from):
                continue
            if event.has_subevents and event.subevents.filter(
                    Q(date_to__gte=now_dt) | Q(date_to__isnull=True, date_from__gte=now_dt)).exists():
                continue
            ResaleAlert.objects.filter(event=event).delete()


def send_alert_mail(alert, mail_texts, items):
    """Emails the alert's address one of the plugin's alert texts, in the
    alert's language, naming `items` (resale products), with the resale page
    and the stop link. The stop link is a bearer link, so the mail is
    sensitive."""
    event = alert.event
    subject, text = mail_texts
    with language(alert.locale, event.settings.region):
        context = {
            'event': str(event.name),
            'items': ', '.join(str(i.name) for i in items),
            'url': eventreverse_absolute(event, 'plugins:resale:page'),
            'stop_url': eventreverse_absolute(event, 'plugins:resale:stop', kwargs={'token': alert.token}),
        }
    return mail(alert.email, subject, text, context, event=event, locale=alert.locale, sensitive=True)


def _mark_alerted(order_id, position_id, item_id):
    """Logs that the ticket's offer mails the resale product's alerts now.
    False, and nothing logged, when one did within `ALERT_PAUSE`. Under the
    order's lock, so of tasks queued up for one ticket only the first mails."""
    ids = {'position': position_id, 'resale_item': item_id}
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order_id)
        # The event's log: a split leaves the ticket's entries on the old order.
        recent = LogEntry.objects.filter(
            event_id=order.event_id, action_type=ALERTED, datetime__gt=now() - ALERT_PAUSE,
        )
        if _holding(recent, **ids):
            return False
        order.log_action(ALERTED, data=ids)
        return True


@app.task(base=EventTask)
def notify_alerts(event, item_id, order_id, position_id=None):
    """Emails the alerts that cover the resale product just offered, in each
    alert's language, but not the address of the order that offered it. Alerts
    left with no products (a deleted resale product) are deleted. Sends nothing
    outside the resale page's window, nor for a ticket that mailed the
    product's alerts within `ALERT_PAUSE`: offering and withdrawing in turns must not mail them
    each time."""
    ResaleAlert.objects.filter(event=event).annotate(n=Count('items')).filter(n=0).delete()
    if not page_open(event):
        return
    seller = Order.objects.filter(pk=order_id).values_list('email', flat=True).first()
    seller = ResaleAlert.normalize_email(seller or '')
    item = event.items.filter(pk=item_id).first()
    alerts = [
        alert for alert in ResaleAlert.objects.filter(event=event, items__pk=item_id).select_related('event')
        if alert.email != seller
    ]
    if not alerts or (position_id is not None and not _mark_alerted(order_id, position_id, item_id)):
        return
    for alert in alerts:
        send_alert_mail(alert, MAIL_ALERT, [item])
