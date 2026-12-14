#
# This file is part of pretix (Community Edition).
#
# Copyright (C) 2014-2020  Raphael Michel and contributors
# Copyright (C) 2020-today pretix GmbH and contributors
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


class PreregistrationApp(AppConfig):
    name = 'pretix.plugins.preregistration'
    verbose_name = _("Preregistration")

    class PretixPluginMeta:
        name = _("Preregistration")
        author = "Nachtschaft"
        category = 'FEATURE'
        version = version
        description = _("Visitors sign up before the sale and get a personal link before the public sale opens.")

    def ready(self):
        from . import signals  # NOQA

    def installed(self, event):
        """On an event that copied another's settings while this plugin was
        off there (so the copy receiver did not run), the settings name a quota
        of that other event: start over, as a copy does."""
        from django_scopes import scopes_disabled

        from pretix.base.models import Quota

        from .settings import setting, start_over

        quota = setting(event, 'quota')
        with scopes_disabled():
            own = quota is not None and Quota.objects.filter(event=event, pk=quota).exists()
        if quota is not None and not own:
            start_over(event)
