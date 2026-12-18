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
"""The resale plugin's webhook events: whoever the organiser tells hears of a
sale and of a refund or hand-over that failed, with the order's code."""
from django.utils.translation import gettext_lazy as _

from pretix.api.webhooks import ParametrizedOrderWebhookEvent

SOLD = 'pretix.plugins.resale.sold'
REFUND_FAILED = 'pretix.plugins.resale.refund_failed'
HANDOVER_FAILED = 'pretix.plugins.resale.handover_failed'


def webhook_events():
    return [
        ParametrizedOrderWebhookEvent(SOLD, _('Resale: ticket sold')),
        ParametrizedOrderWebhookEvent(REFUND_FAILED, _('Resale: refund failed')),
        ParametrizedOrderWebhookEvent(HANDOVER_FAILED, _('Resale: hand-over failed')),
    ]
