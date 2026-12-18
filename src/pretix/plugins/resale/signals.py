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
from django.dispatch import receiver
from django.utils.translation import gettext_lazy as _

from pretix.api.signals import register_webhook_events
from pretix.base.logentrytypes import OrderLogEntryType, log_entry_types
from pretix.base.models import Event
from pretix.base.notifications import ParametrizedOrderNotificationType
from pretix.base.signals import (
    register_data_shredders, register_mail_placeholders,
    register_notification_types, register_sales_channel_types,
)

from .channels import ResaleSalesChannelType
from .placeholders import placeholders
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
