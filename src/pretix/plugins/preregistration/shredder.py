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
from django.utils.translation import gettext, gettext_lazy as _

from pretix.base.shredder import BaseDataShredder, EmailAddressShredder

from .models import Preregistration


class PreregistrationShredder(BaseDataShredder):
    """Removes the sign-ups' addresses by deleting the sign-ups. Their links'
    vouchers stay: orders may hang on them, and they hold no address."""
    identifier = 'preregistration'
    verbose_name = _('Preregistration sign-ups')

    @property
    def description(self):
        # pretix's own email shredder by its name, as the shredder page lists it.
        return gettext('This will delete all sign-ups for preregistration, with their email addresses. The '
                       'links already sent keep working until they expire. The link emails themselves are '
                       'removed by the "{emails}" shredder.').format(emails=EmailAddressShredder.verbose_name)

    def generate_files(self):
        from .views import signups_csv
        yield 'preregistration-signups.csv', 'text/csv', signups_csv(self.event)

    def shred_data(self, progress_callback=None):
        Preregistration.objects.filter(event=self.event).delete()
