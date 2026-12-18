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

from django.dispatch import receiver
from django.urls import resolve, reverse
from django.utils.translation import gettext_lazy as _

from pretix.api.signals import register_webhook_events
from pretix.base.logentrytypes import OrderLogEntryType, log_entry_types
from pretix.base.models import Event
from pretix.base.notifications import ParametrizedOrderNotificationType
from pretix.base.signals import (
    event_copy_data, register_data_shredders, register_mail_placeholders,
    register_notification_types, register_sales_channel_types,
)
from pretix.control.signals import nav_event_settings

from .channels import ResaleSalesChannelType, ensure_channel
from .placeholders import placeholders
from .settings import resale_map
from .shredder import ResaleAlertShredder
from .webhooks import HANDOVER_FAILED, REFUND_FAILED, webhook_events

PLUGIN = 'pretix.plugins.resale'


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
@log_entry_types.new(PLUGIN + '.withdrawn', _('Resale: the offer was withdrawn.'))
@log_entry_types.new(PLUGIN + '.sold', _('Resale: the ticket was sold.'))
@log_entry_types.new(PLUGIN + '.bought', _('Resale: the ticket was bought through resale.'))
@log_entry_types.new(PLUGIN + '.late_payment_refunded', _('Resale: a late payment was refunded.'))
@log_entry_types.new(PLUGIN + '.refunded', _('Resale: the seller was refunded.'))
@log_entry_types.new(REFUND_FAILED, _('Resale: the refund failed.'))
@log_entry_types.new(HANDOVER_FAILED, _('Resale: the hand-over failed.'))
@log_entry_types.new(PLUGIN + '.gone', _('Resale: the ticket was no longer available, the order was cancelled '
                                         'and the payment refunded.'))
@log_entry_types.new(PLUGIN + '.seller_cancelled_after_sale',
                     _('Resale: the seller cancelled the order after the ticket was sold.'))
class ResaleLogEntryType(OrderLogEntryType):
    pass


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
