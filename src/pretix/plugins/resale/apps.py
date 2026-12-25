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
from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _

from pretix import __version__ as version


class ResaleApp(AppConfig):
    name = 'pretix.plugins.resale'
    verbose_name = _("Ticket resale")

    class PretixPluginMeta:
        name = _("Ticket resale")
        author = "Element42"
        category = 'FEATURE'
        version = version
        description = _(
            "Ticket holders who cannot come resell their tickets at a fixed price on a resale page of the event."
        )

    def ready(self):
        from . import settings, signals  # NOQA

    def installed(self, event):
        """Enabling the plugin for an event gives its organiser the resale
        sales channel, once. Settings that name another event's products are
        dropped: a copy made without the plugin has those of its source."""
        from .channels import ensure_channel
        from .settings import resale_map

        ensure_channel(event.organizer)
        mapped = resale_map(event)
        if mapped and event.items.filter(pk__in=mapped).count() != len(mapped):
            for key in ('resale_map', 'resale_enabled', 'resale_starts', 'resale_ends', 'resale_charge_tax_rule'):
                event.settings.delete(key)
