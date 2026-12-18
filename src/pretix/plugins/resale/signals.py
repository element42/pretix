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

from pretix.base.models import Event
from pretix.base.notifications import ParametrizedOrderNotificationType
from pretix.base.signals import (
    register_notification_types, register_sales_channel_types,
)

from .channels import ResaleSalesChannelType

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
