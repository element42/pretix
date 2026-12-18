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
import logging

from django.db import transaction
from django.dispatch import receiver
from django.template.loader import get_template
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _

from pretix.base.models import Checkin, Event, Order
from pretix.base.notifications import ParametrizedOrderNotificationType
from pretix.base.signals import (
    checkin_created, order_canceled, order_changed, order_expired,
    order_reactivated, orderposition_blocked_display,
    register_notification_types, register_sales_channel_types,
)
from pretix.multidomain.urlreverse import eventreverse
from pretix.presale.signals import order_info

from .channels import ResaleSalesChannelType
from .models import ResaleOffer
from .services import offers
from .settings import resale_item_ids

PLUGIN = 'pretix.plugins.resale'
REFUND_FAILED = 'pretix.plugins.resale.refund_failed'
HANDOVER_FAILED = 'pretix.plugins.resale.handover_failed'


@receiver(register_sales_channel_types, dispatch_uid='resale_sales_channel_type')
def register_channel_type(sender, **kwargs):
    return ResaleSalesChannelType()


@receiver(register_notification_types, dispatch_uid='resale_notification_types')
def register_notifications(sender, **kwargs):
    """The organiser's notices when a resale step fails, logged on the order
    concerned. pretix asks for all types (no sender) to know which log
    entries notify, and per event for its settings, which leave these out
    where the plugin is off."""
    if isinstance(sender, Event) and PLUGIN not in sender.get_plugins():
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
    )


# Offering and withdrawing (services/offers.py): the order page, the sold
# ticket's reason, and the events that take a ticket off offer or resize a
# resale product's quota.

logger = logging.getLogger(__name__)

FAILED = 'pretix.plugins.resale.failed'
SELLER_CANCELLED_AFTER_SALE = 'pretix.plugins.resale.seller_cancelled_after_sale'


@receiver(register_notification_types, dispatch_uid='resale_offer_notification_types')
def register_offer_notifications(sender, **kwargs):
    """The organiser's notices from the offer receivers: a step that failed,
    and a seller's order cancelled after its ticket was sold."""
    if isinstance(sender, Event) and PLUGIN not in sender.get_plugins():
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
    )


def _guarded(order, step, work):
    """Runs `work` in a savepoint, so a failure (a lock timeout, an integrity
    error) rolls back only that work and never reaches the payment, scan or
    cancellation that sent the signal. The failure is logged on the order
    after the savepoint, which notifies the organiser."""
    try:
        with transaction.atomic():
            work()
    except Exception as e:
        logger.exception('Resale step %s failed for order %s', step, order.code)
        try:
            order.log_action(FAILED, data={'step': step, 'error': '{}: {}'.format(type(e).__name__, e)})
        except Exception:
            logger.exception('Could not log the failed resale step %s for order %s', step, order.code)


def _force_withdraw(order, step, offer):
    _guarded(order, step, lambda: offers.withdraw(offer, forced=True))


def _withdraw_cancelled(order, step):
    """Takes the order's cancelled tickets off offer, without an email."""
    open_offers = ResaleOffer.objects.filter(
        position__order=order, state=ResaleOffer.STATE_OFFERED,
    ).select_related('position', 'resale_item')
    for offer in open_offers:
        if order.status == Order.STATUS_CANCELED or offer.position.canceled:
            _force_withdraw(order, step, offer)


def _sync_buyer_side(order, step):
    """Resizes the quota of each resale product the order holds."""
    ids = resale_item_ids(order.event)
    if not ids:
        return
    held = set(order.all_positions.filter(item_id__in=ids).values_list('item_id', flat=True))
    for item in order.event.items.filter(pk__in=held):
        _guarded(order, step, lambda item=item: offers.sync_quota(item))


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
    position = checkin.position
    for offer in ResaleOffer.objects.filter(position=position, state=ResaleOffer.STATE_OFFERED):
        _force_withdraw(position.order, 'checkin_created', offer)


def _report_cancelled_after_sale(order):
    """A seller's ticket cancelled after it was sold frees a place in the
    main quota while the buyer's ticket stays valid: logged on the seller's
    order for the organiser, who is notified. The cancellation stands."""
    sold = ResaleOffer.objects.filter(
        position__order=order, state__in=offers.HANDED_OVER,
    ).select_related('position', 'buyer_position__order')
    for offer in sold:
        if order.status != Order.STATUS_CANCELED and not offer.position.canceled:
            continue
        buyer = offer.buyer_position
        order.log_action(SELLER_CANCELLED_AFTER_SALE, data={
            'offer': offer.pk,
            'position': offer.position_id,
            'positionid': offer.position.positionid,
            'state': offer.state,
            'buyer_order': buyer.order.code if buyer else None,
        })


@receiver(order_canceled, dispatch_uid='resale_order_canceled')
def on_order_canceled(sender, order, **kwargs):
    _withdraw_cancelled(order, 'order_canceled')
    _guarded(order, 'order_canceled', lambda: _report_cancelled_after_sale(order))
    _sync_buyer_side(order, 'order_canceled')


@receiver(order_changed, dispatch_uid='resale_order_changed')
def on_order_changed(sender, order, **kwargs):
    _withdraw_cancelled(order, 'order_changed')
    _sync_buyer_side(order, 'order_changed')


@receiver(order_expired, dispatch_uid='resale_order_expired')
def on_order_expired(sender, order, **kwargs):
    _sync_buyer_side(order, 'order_expired')


@receiver(order_reactivated, dispatch_uid='resale_order_reactivated')
def on_order_reactivated(sender, order, **kwargs):
    _sync_buyer_side(order, 'order_reactivated')


def resale_page_url(event):
    """The resale page (spec, "Address"), event-scoped at `doorverkoop/`."""
    return eventreverse(event, 'presale:event.index') + 'doorverkoop/'


@receiver(order_info, dispatch_uid='resale_order_info')
def order_info_panel(sender, order, request, **kwargs):
    """The order page's resale panel: per ticket, "Resell" while it can be
    offered, "Offered for resale" with "Withdraw", or "Resold"; and while
    resale is open, a link to the resale page."""
    event = sender
    if not event.settings.resale_enabled:
        return ''
    now_dt = now()
    is_open = offers.resale_open(event, now_dt)
    latest = {}
    for offer in ResaleOffer.objects.filter(position__order=order).order_by('created', 'pk'):
        latest[offer.position_id] = offer
    rows = []
    for position in order.positions.select_related('item', 'variation'):
        offer = latest.get(position.pk)
        url = eventreverse(event, 'plugins:resale:offer', kwargs={
            'order': order.code, 'secret': order.secret, 'position': position.positionid,
        })
        if offer and offer.state == ResaleOffer.STATE_OFFERED:
            state = 'offered'
        elif offer and offer.state in offers.HANDED_OVER:
            state = 'sold'
        elif offers.can_offer(position, now_dt):
            state = 'resell'
        else:
            continue
        rows.append({
            'label': offers.ticket_label(position), 'state': state,
            'offer_url': url, 'withdraw_url': url + 'withdraw/',
        })
    if not rows and not is_open:
        return ''
    return get_template('pretixplugins/resale/order_info.html').render({
        'rows': rows,
        'page_url': resale_page_url(event) if is_open else None,
    }, request=request)
