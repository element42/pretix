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
from django.db import models
from django.db.models.functions import Lower
from django_scopes import ScopedManager

from pretix.base.models import Event, OutgoingMail, Voucher


class Preregistration(models.Model):
    """A visitor's sign-up for an event's head start: one per event and address."""
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name='preregistrations')
    email = models.EmailField(max_length=254)
    locale = models.CharField(max_length=50)
    created = models.DateTimeField(auto_now_add=True)
    voucher = models.ForeignKey(Voucher, null=True, on_delete=models.SET_NULL)
    sent = models.DateTimeField(null=True)
    # The link's latest email, for its state in the list of sign-ups; pretix's
    # email shredder and its clean-up of old mails delete it.
    mail = models.ForeignKey(OutgoingMail, null=True, on_delete=models.SET_NULL, related_name='+')

    objects = ScopedManager(organizer='event__organizer')

    class Meta:
        constraints = [
            # Lower-cased in the database too: bulk_create and update skip save().
            models.UniqueConstraint(Lower('email'), 'event', name='preregistration_unique_event_lower_email'),
        ]

    @staticmethod
    def normalize_email(email):
        """The form an address is stored and looked up in."""
        return email.strip().lower()

    def save(self, *args, **kwargs):
        self.email = self.normalize_email(self.email)
        super().save(*args, **kwargs)
