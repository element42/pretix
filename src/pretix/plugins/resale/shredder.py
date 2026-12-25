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
from django.utils.translation import gettext_lazy as _

from pretix.base.shredder import BaseDataShredder

from .models import ResaleAlert


class ResaleAlertShredder(BaseDataShredder):
    """Removes the alerts, which hold email addresses. The offers stay: orders
    depend on them, and they hold no address."""
    identifier = 'resale_alerts'
    verbose_name = _('Resale alerts')
    description = _('This will delete all resale alerts of the event, with their email addresses. Resale offers '
                    'stay, since orders depend on them.')

    def generate_files(self):
        return []

    def shred_data(self, progress_callback=None):
        ResaleAlert.delete_all(ResaleAlert.objects.filter(event=self.event))
