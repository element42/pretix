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
from django.core.management.base import BaseCommand, CommandError

from pretix.plugins.preregistration import pass_


class Command(BaseCommand):
    help = ("Sends the preregistration links that are due, releases the links' holds at the sale "
            "start and logs the opening. Fails when an event's pass failed, a link failed to send, "
            "or sign-ups are still without a link 10 minutes after the sending began, so the "
            "timer's unit fails and the host alerts; also when sign-ups wait on an event without "
            "a sale start or link time. Nothing is sent or reported once pretix's shop has "
            "closed: after the sale end, or without one, after the event's end or first day. "
            "An email the mail worker fails to deliver after the send is not seen here.")

    def handle(self, *args, **options):
        problems = pass_.run_pass()
        if problems:
            raise CommandError('Preregistration: ' + '; '.join(problems))
