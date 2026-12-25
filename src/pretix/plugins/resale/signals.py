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
import json
import logging

from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.template.loader import get_template
from django.urls import resolve, reverse
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django_scopes import scopes_disabled

from pretix.api.signals import register_webhook_events
from pretix.base.logentrytypes import OrderLogEntryType, log_entry_types
from pretix.base.models import Checkin, Event, Order, Quota
from pretix.base.notifications import ParametrizedOrderNotificationType
from pretix.base.services.cart import CartError
from pretix.base.services.orders import OrderError
from pretix.base.signals import (
    EventPluginSignal, checkin_created, event_copy_data, order_canceled,
    order_changed, order_expired, order_paid, order_reactivated,
    orderposition_blocked_display, periodic_task, register_data_shredders,
    register_mail_placeholders, register_notification_types,
    register_sales_channel_types, validate_cart, validate_order,
)
from pretix.control.signals import nav_event_settings
from pretix.helpers.periodic import minimum_interval
from pretix.multidomain.urlreverse import eventreverse
from pretix.presale.signals import front_page_buttons, order_position_actions

from .channels import ResaleSalesChannelType, ensure_channel
from .models import ResaleOffer
from .placeholders import placeholders
from .services import handover, offers, refunds
from .settings import resale_item_ids, resale_map
from .shredder import ResaleAlertShredder
from .webhooks import HANDOVER_FAILED, REFUND_FAILED, webhook_events

PLUGIN = 'pretix.plugins.resale'

alert_form_fields = EventPluginSignal()
"""
Arguments: none

Sent when the resale page builds its alert form. Receivers return a dictionary
of ``{name: django.forms.Field}``; the fields are shown after the email
field, in the receivers' order. Names the form owns (``email``, ``items``,
``website``, ``started``) are ignored, as is a name an earlier receiver took.
The fields' cleaned values reach ``alert_stored`` as ``data``. Each form
gets its own copy of a field, so a receiver may return the same instances
every time. A receiver that raises is logged and its fields are left out; the
page still works.

As with all event plugin signals, the ``sender`` keyword argument will contain the event.
"""

alert_stored = EventPluginSignal()
"""
Arguments: ``email``, ``locale``, ``data``

Sent once an alert sign-up is stored and committed, through ``send_robust``:
a receiver that raises is logged and never fails the sign-up. ``email`` is
the alert's address as stored, ``locale`` the visitor's language and
``data`` the cleaned values of the fields from ``alert_form_fields``. It is
not sent for a sign-up that is refused (the honeypot, the time stamp, the
rate limit).

As with all event plugin signals, the ``sender`` keyword argument will contain the event.
"""


@receiver(register_sales_channel_types, dispatch_uid='resale_sales_channel_type')
def register_channel_type(sender, **kwargs):
    return ResaleSalesChannelType()


def _notifies(sender):
    """Whether the plugin's notices apply: for an event, while it has the
    plugin or something left to settle, whose failures still count."""
    return not isinstance(sender, Event) or PLUGIN in sender.get_plugins() or \
        offers.resale_events().filter(pk=sender.pk).exists()


@receiver(register_notification_types, dispatch_uid='resale_notification_types')
def register_notifications(sender, **kwargs):
    """The organiser's notices when a resale step fails, logged on the order
    concerned. pretix asks for all types (no sender) to know which log
    entries notify, and per event for its settings, which leave these out
    where they cannot apply (`_notifies`)."""
    if not _notifies(sender):
        return []
    return (
        ParametrizedOrderNotificationType(
            sender, REFUND_FAILED, _('Resale: refund failed'),
            _('Resale: the refund for order {order.code} failed'),
        ),
        ParametrizedOrderNotificationType(
            sender, HANDOVER_FAILED, _('Resale: hand-over failed'),
            _('Resale: the hand-over for order {order.code} failed'),
        ),
        ParametrizedOrderNotificationType(
            sender, handover.LATE_LEFT, _('Resale: late payment left for the organiser'),
            _('Resale: a late payment for order {order.code} needs a manual refund'),
        ),
    )


@receiver(register_mail_placeholders, dispatch_uid='resale_mail_placeholders')
def register_resale_placeholders(sender, **kwargs):
    return placeholders()


@receiver(register_webhook_events, dispatch_uid='resale_webhooks')
def register_resale_webhooks(sender, **kwargs):
    return webhook_events()


@receiver(register_data_shredders, dispatch_uid='resale_shredder')
def register_resale_shredder(sender, **kwargs):
    return ResaleAlertShredder


@log_entry_types.new(PLUGIN + '.offered', _('Resale: the ticket was offered for resale.'))
@log_entry_types.new(PLUGIN + '.alerted', _('Resale: the alerts were emailed about the offered ticket.'))
@log_entry_types.new(PLUGIN + '.withdrawn', _('Resale: the offer was withdrawn.'))
@log_entry_types.new(PLUGIN + '.sold', _('Resale: the ticket was sold.'))
@log_entry_types.new(PLUGIN + '.bought', _('Resale: the ticket was bought through resale.'))
@log_entry_types.new(PLUGIN + '.late_payment_refunded', _('Resale: a late payment was refunded.'))
@log_entry_types.new(PLUGIN + '.refunded', _('Resale: the seller was refunded.'))
@log_entry_types.new(HANDOVER_FAILED, _('Resale: the hand-over failed.'))
@log_entry_types.new(PLUGIN + '.gone', _('Resale: the ticket was no longer available, the order was cancelled '
                                         'and the payment refunded.'))
@log_entry_types.new(PLUGIN + '.seller_cancelled_after_sale',
                     _('Resale: the seller cancelled the order after the ticket was sold.'))
@log_entry_types.new(PLUGIN + '.buyer_cancelled_after_sale',
                     _("Resale: the buyer's order was cancelled after the ticket was handed over."))
@log_entry_types.new(PLUGIN + '.late_payment_left', _('Resale: a late payment was left for the organiser to refund.'))
@log_entry_types.new(PLUGIN + '.refund_retried', _('Resale: the refund of the cancelled order was retried.'))
@log_entry_types.new(PLUGIN + '.failed', _('Resale: a step failed.'))
class ResaleLogEntryType(OrderLogEntryType):
    pass


@log_entry_types.new(REFUND_FAILED, _('Resale: the refund failed.'))
class RefundFailedLogEntryType(OrderLogEntryType):
    """A failed refund; one that could not start is retried, and says so, as
    does one held back because the seller may have the money already."""
    def display(self, logentry, data):
        if data.get('reason') == refunds.ERROR_RETRYING:
            return _('Resale: the refund could not start and will be retried.')
        if data.get('reason') == refunds.EXTERNAL_REFUND:
            return _('Resale: the seller was not refunded, as this order has a refund made outside pretix. Check what '
                     'they received before you refund anything.')
        return super().display(logentry, data)


@receiver(nav_event_settings, dispatch_uid='resale_nav_settings')
def navbar_settings(sender, request, **kwargs):
    if not request.user.has_event_permission(request.organizer, request.event, 'event.settings.general:write',
                                             request=request):
        return []
    url = resolve(request.path_info)
    return [{
        'label': _('Resale'),
        'url': reverse('plugins:resale:settings', kwargs={
            'event': request.event.slug,
            'organizer': request.organizer.slug,
        }),
        'active': url.namespace == 'plugins:resale' and url.url_name == 'settings',
    }]


@receiver(event_copy_data, dispatch_uid='resale_copy')
def copy_settings(sender, other, item_map, tax_map, **kwargs):
    """pretix has copied the settings: the copy's map and charge tax rule
    point at the copied products and tax rule (an entry whose products were
    not copied goes), its organiser has the resale channel, and resale is
    off until it is turned on there."""
    channel = ensure_channel(sender.organizer)
    mapping = {
        str(item_map[ticket].pk): item_map[resale].pk
        for ticket, resale in resale_map(other).items()
        if ticket != resale and ticket in item_map and resale in item_map
    }
    sender.settings.resale_map = json.dumps(mapping)
    # On every copy, also within one organiser: each mapped resale product is sold in the copy's
    # resale channel only, as the settings page requires (so the map survives the next save), and
    # the window belongs to the old dates.
    for item in sender.items.filter(pk__in={int(resale) for resale in mapping.values()}):
        item.all_sales_channels = False
        item.save(update_fields=['all_sales_channels'])
        item.limit_sales_channels.set([channel])
    sender.settings.delete('resale_starts')
    sender.settings.delete('resale_ends')
    rule = tax_map.get(other.settings.resale_charge_tax_rule)
    if rule:
        sender.settings.resale_charge_tax_rule = rule.pk
    else:
        sender.settings.delete('resale_charge_tax_rule')
    sender.settings.resale_enabled = False
    # The quotas were copied with their sizes, the offers they count were not.
    with scopes_disabled():
        products = resale_item_ids(other) | {item.pk for item in offers.quota_products(other)}
        copied = [item_map[pk] for pk in sorted(products) if pk in item_map]
    for item in copied:
        offers.sync_quota(item, lock=False)


def _sync_after_commit(event_id):
    transaction.on_commit(lambda: offers.sync_event_quotas(event_id), robust=True)


@receiver(post_delete, sender=Order, dispatch_uid='resale_order_deleted')
def on_order_deleted(sender, instance, **kwargs):
    """A deleted test order takes its offers, or its place as a buyer, along."""
    _sync_after_commit(instance.event_id)


@receiver(post_save, sender=Event, dispatch_uid='resale_event_saved')
def on_event_saved(sender, instance, created, raw=False, **kwargs):
    """Turning test mode on or off changes which offers are for sale."""
    if not created and not raw:
        _sync_after_commit(instance.pk)


@receiver(post_save, sender=Quota, dispatch_uid='resale_quota_saved')
def on_quota_saved(sender, instance, raw=False, update_fields=None, **kwargs):
    """A resale product's quota made or resized by the organiser. Not the
    plugin's own resize, which saves the size alone."""
    if not raw and set(update_fields or ()) != {'size'}:
        _sync_after_commit(instance.event_id)


# Offering and withdrawing (services/offers.py): the order page, the sold
# ticket's reason, and the events that take a ticket off offer or resize a
# resale product's quota.

logger = logging.getLogger(__name__)

FAILED = offers.FAILED
SELLER_CANCELLED_AFTER_SALE = 'pretix.plugins.resale.seller_cancelled_after_sale'
BUYER_CANCELLED_AFTER_SALE = 'pretix.plugins.resale.buyer_cancelled_after_sale'


@receiver(register_notification_types, dispatch_uid='resale_offer_notification_types')
def register_offer_notifications(sender, **kwargs):
    """The organiser's notices from the offer receivers: a step that failed,
    and a seller's or a buyer's order cancelled after the ticket was sold."""
    if not _notifies(sender):
        return []
    return (
        ParametrizedOrderNotificationType(
            sender, FAILED, _('Resale: a step failed'),
            _('Resale: a step for order {order.code} failed'),
        ),
        ParametrizedOrderNotificationType(
            sender, SELLER_CANCELLED_AFTER_SALE, _("Resale: seller's order cancelled after the sale"),
            _('Resale: order {order.code} was cancelled after its ticket was resold'),
        ),
        ParametrizedOrderNotificationType(
            sender, BUYER_CANCELLED_AFTER_SALE, _("Resale: buyer's order cancelled after the sale"),
            _('Resale: order {order.code} was cancelled after a resold ticket was handed over to it'),
        ),
    )


def _guarded(order, step, work):
    """Runs a receiver's whole work in a savepoint, so a failure (a lock
    timeout, an integrity error) rolls back only that work and never reaches
    the payment, scan or cancellation that sent the signal. The failure is
    logged on the order after the savepoint, which notifies the organiser.
    `order` may be a callable that gives the order, read only for the log."""
    try:
        with transaction.atomic():
            work()
    except Exception as e:
        logger.exception('Resale step %s failed', step)
        try:
            target = order() if callable(order) else order
            target.log_action(FAILED, data={'step': step, 'error': '{}: {}'.format(type(e).__name__, e)})
        except Exception:
            logger.exception('Could not log the failed resale step %s', step)


def _unsellable_offers(order):
    """The order's open offers whose ticket can no longer be sold."""
    return [
        offer for offer in ResaleOffer.objects.filter(
            position__order=order, state=ResaleOffer.STATE_OFFERED,
        ).select_related('position__order', 'resale_item')
        if offers.unsellable_reason(offer) is not None
    ]


def _buyer_items(order):
    """The resale products the order holds, or held as a buyer: a buyer's
    ticket changed to another product leaves no place behind."""
    ids = resale_item_ids(order.event)
    held = set(order.all_positions.filter(item_id__in=ids).values_list('item_id', flat=True)) if ids else set()
    held |= set(ResaleOffer.objects.filter(buyer_position__order=order).values_list('resale_item_id', flat=True))
    return list(order.event.items.filter(pk__in=held))


def _withdraw_and_sync(event, to_withdraw, to_sync):
    """Withdraws the offers (`offers.withdraw`, forced) and resizes the quotas,
    under one lock on the quotas of every resale product involved."""
    items = {o.resale_item_id: o.resale_item for o in to_withdraw}
    items.update((i.pk, i) for i in to_sync)
    if not items:
        return
    offers.lock_quotas(items.values(), event)
    for offer in to_withdraw:
        offers.withdraw(offer, forced=True, lock=False)
    for item in to_sync:
        offers.sync_quota(item, lock=False)


def _report_cancelled_after_sale(order):
    """A ticket cancelled after its sale, logged once per offer on the
    cancelled order for the organiser, who is notified. The cancellation
    stands. A seller's frees a place in the main quota while the buyer's
    ticket stays valid. A buyer's leaves the seat empty, as the seller's
    ticket stays blocked and is still refunded; one the buyer has sold on
    is a seller's."""
    sold = ResaleOffer.objects.filter(state__in=offers.HANDED_OVER)
    for action, found, ticket, other, other_key in (
        (SELLER_CANCELLED_AFTER_SALE, sold.filter(position__order=order),
         'position', 'buyer_position', 'buyer_order'),
        (BUYER_CANCELLED_AFTER_SALE, sold.filter(buyer_position__order=order).exclude(
            buyer_position__in=sold.values('position')), 'buyer_position', 'position', 'seller_order'),
    ):
        reported = None
        for offer in found.select_related('position__order', 'buyer_position__order'):
            position, other_position = getattr(offer, ticket), getattr(offer, other)
            if order.status != Order.STATUS_CANCELED and not position.canceled:
                continue
            if reported is None:
                reported = {
                    e.parsed_data.get('offer') for e in order.all_logentries().filter(action_type=action)
                }
            if offer.pk in reported:
                continue
            order.log_action(action, data={
                'offer': offer.pk,
                'position': position.pk,
                'positionid': position.positionid,
                'state': offer.state,
                other_key: other_position.order.code if other_position else None,
            })
            reported.add(offer.pk)


@receiver(orderposition_blocked_display, dispatch_uid='resale_blocked_display')
def blocked_display(sender, orderposition, block_name, **kwargs):
    if block_name == offers.BLOCK_SOLD:
        return offers.BLOCK_SOLD_DISPLAY


@receiver(checkin_created, dispatch_uid='resale_checkin_created')
def on_checkin(sender, checkin, **kwargs):
    """Checking a ticket in takes it off offer, with no email. A withdraw
    that fails leaves the check-in standing."""
    if checkin.type != Checkin.TYPE_ENTRY or checkin.position_id is None:
        return

    def work():
        open_offers = list(ResaleOffer.objects.filter(
            position_id=checkin.position_id, state=ResaleOffer.STATE_OFFERED,
        ).select_related('resale_item'))
        _withdraw_and_sync(checkin.position.order.event, open_offers, [])

    _guarded(lambda: checkin.position.order, 'checkin_created', work)


@receiver(order_canceled, dispatch_uid='resale_order_canceled')
def on_order_canceled(sender, order, **kwargs):
    def work():
        _withdraw_and_sync(order.event, _unsellable_offers(order), _buyer_items(order))
        _report_cancelled_after_sale(order)

    _guarded(order, 'order_canceled', work)


@receiver(order_changed, dispatch_uid='resale_order_changed')
def on_order_changed(sender, order, **kwargs):
    """A change of the order withdraws the offers of tickets it leaves
    unsellable (cancelled, blocked, at another price or of another product,
    or on an order back to pending) and resizes the quotas, except the hand-over's own change of a
    seller's order, which has done both."""
    if handover.is_own_change(order):
        return

    def work():
        _withdraw_and_sync(order.event, _unsellable_offers(order), _buyer_items(order))
        _report_cancelled_after_sale(order)

    _guarded(order, 'order_changed', work)


def _has_voucher(event, positions):
    ids = resale_item_ids(event)
    return any(p.voucher_id and p.item_id in ids for p in positions)


NO_VOUCHERS = _('Vouchers cannot be used for resale tickets. Choose your tickets on the resale page again, without a '
                'voucher.')


@receiver(validate_cart, dispatch_uid='resale_validate_cart')
def refuse_voucher_in_cart(sender, positions, **kwargs):
    """A voucher would lower what the buyer pays while the seller is refunded
    in full: a resale ticket with one does not reach the checkout."""
    if _has_voucher(sender, positions):
        raise CartError(NO_VOUCHERS)


@receiver(validate_order, dispatch_uid='resale_validate_order')
def refuse_voucher_in_order(sender, positions, **kwargs):
    """The same for an order placed from a checkout page opened before."""
    if _has_voucher(sender, positions):
        raise OrderError(NO_VOUCHERS)


@receiver(order_expired, dispatch_uid='resale_order_expired')
def on_order_expired(sender, order, **kwargs):
    _guarded(order, 'order_expired', lambda: _withdraw_and_sync(
        order.event, _unsellable_offers(order), _buyer_items(order)))


@receiver(order_reactivated, dispatch_uid='resale_order_reactivated')
def on_order_reactivated(sender, order, **kwargs):
    _guarded(order, 'order_reactivated', lambda: _withdraw_and_sync(order.event, [], _buyer_items(order)))


@receiver(order_paid, dispatch_uid='resale_order_paid')
def on_order_paid(sender, order, **kwargs):
    """A paid resale order takes over the oldest offers (services/handover.py)."""
    _guarded(order, 'order_paid', lambda: handover.hand_over(order))


@receiver(periodic_task, dispatch_uid='resale_periodic_task')
def on_periodic_task(sender, **kwargs):
    """The plugin's periodic work. Each step guards each order in a
    savepoint of its own, so one order's failure leaves the others alone;
    this catches only what escapes a step. Offers that cannot be sold go
    first, so the hand-over's retry does not meet them."""
    try:
        offers.withdraw_unsellable()
    except Exception:
        logger.exception('Resale step withdraw unsellable failed')
    try:
        offers.sync_all_quotas()
    except Exception:
        logger.exception('Resale step size the quotas failed')
    try:
        handover.reconcile(now())
    except Exception:
        logger.exception('Resale step reconcile failed')
    try:
        handover.refund_late_payments(now())
    except Exception:
        logger.exception('Resale step late payments failed')
    try:
        offers.delete_ended_alerts(now())
    except Exception:
        logger.exception('Resale step delete ended alerts failed')


@receiver(periodic_task, dispatch_uid='resale_refund_due')
@minimum_interval(minutes_after_success=5)
def on_periodic_refund(sender, **kwargs):
    """Refunds the sellers whose grace days have passed (services/refunds.py).
    The interval is a courtesy; each offer's row lock is the guard."""
    try:
        refunds.refund_due(now())
    except Exception:
        logger.exception('Resale step refund_due failed')


def resale_page_url(event):
    """The resale page (spec, "Address"), event-scoped at `resale/`."""
    return eventreverse(event, 'plugins:resale:page')


def _latest_offers(request, order):
    """Each of the order's tickets' latest offer, read once per request."""
    cache = request.__dict__.setdefault('_resale_latest_offers', {})
    if order.pk not in cache:
        latest = {}
        for offer in ResaleOffer.objects.filter(position__order=order).order_by('created', 'pk'):
            latest[offer.position_id] = offer
        cache[order.pk] = latest
    return cache[order.pk]


def _order_actions(request, order, latest):
    """The "Resale" button to the resale page among the order's buttons,
    while the order has an open offer: rendered once per request, as the
    page keeps only one answer however many tickets it asks."""
    cache = request.__dict__.setdefault('_resale_order_actions', {})
    if order.pk not in cache:
        cache[order.pk] = ''
        if any(o.state == ResaleOffer.STATE_OFFERED for o in latest.values()):
            cache[order.pk] = get_template('pretixplugins/resale/order_actions.html').render({
                'page_url': resale_page_url(order.event),
            }, request=request)
    return cache[order.pk]


@receiver(order_position_actions, dispatch_uid='resale_order_position_actions')
def position_actions(sender, order, position, request, **kwargs):
    """The ticket's resale state on the order page: "Resell" beside its
    downloads while it can be offered; for an open offer, also while resale
    is off, "Offered for resale" under the ticket's name, "Withdraw"
    beside its downloads and an orange row (tone warning). A resold ticket
    only gets a red row (tone danger): its blocked reason reads "Resold".
    While the order has an open offer, a "Resale" button to the resale
    page stands among the order's buttons."""
    event = sender
    latest = _latest_offers(request, order)
    answer = {}
    order_actions = _order_actions(request, order, latest)
    if order_actions:
        answer['order_actions'] = order_actions
    offer = latest.get(position.pk)
    if offer and offer.state == ResaleOffer.STATE_OFFERED:
        state = 'offered'
        answer['status'] = _('Offered for resale')
        answer['tone'] = 'warning'
    elif offer and offer.state in offers.HANDED_OVER:
        answer['tone'] = 'danger'
        return answer
    elif offers.can_offer(position, latest_offer=offer):
        state = 'resell'
    else:
        return answer
    kwargs = {'order': order.code, 'secret': order.secret, 'position': position.positionid}
    answer['actions'] = get_template('pretixplugins/resale/position_actions.html').render({
        'state': state,
        'offer_url': eventreverse(event, 'plugins:resale:offer', kwargs=kwargs),
        'withdraw_url': eventreverse(event, 'plugins:resale:withdraw', kwargs=kwargs),
    }, request=request)
    return answer


@receiver(front_page_buttons, dispatch_uid='resale_front_page_buttons')
def front_page_button(sender, request, **kwargs):
    """The event page's "Resale" button, after "Voucher", while resale is on,
    its window is open and the event has an active resale product."""
    event = sender
    if not offers.page_open(event) or not resale_item_ids(event):
        return ''
    if not event.items.filter(pk__in=resale_item_ids(event), active=True).exists():
        return ''
    return get_template('pretixplugins/resale/front_link.html').render({
        'page_url': resale_page_url(event),
    }, request=request)
