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
from django.db.models import Max
from django.utils.translation import gettext_lazy as _
from i18nfield.strings import LazyI18nString

from pretix.base.channels import SalesChannelType

IDENTIFIER = 'resale'


class ResaleSalesChannelType(SalesChannelType):
    """The channel resale orders are placed in: started from the resale page
    (`presale_cart`), never created by default, and refusing a payment on an
    expired order, whose ticket may have gone to someone else."""
    identifier = IDENTIFIER
    verbose_name = _('Resale')
    description = _('Tickets that their holders offer for resale, sold on the resale page of the event.')
    icon = 'exchange'
    default_created = False
    multiple_allowed = False
    discounts_supported = False
    presale_cart = True
    accept_late_payments = False
    required_event_plugin = 'pretix.plugins.resale'


def ensure_channel(organizer):
    """The organiser's resale sales channel, created if it lacks one, after
    the organiser's other channels."""
    channel = organizer.sales_channels.filter(identifier=IDENTIFIER).first()
    if channel is None:
        last = organizer.sales_channels.aggregate(m=Max('position'))['m']
        channel, _created = organizer.sales_channels.get_or_create(
            identifier=IDENTIFIER,
            defaults={
                'label': LazyI18nString.from_gettext(ResaleSalesChannelType.verbose_name),
                'type': IDENTIFIER,
                'position': 0 if last is None else last + 1,
            },
        )
    return channel
