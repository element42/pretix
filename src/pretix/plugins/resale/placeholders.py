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
"""The ``{resale_note}`` placeholder for the order emails."""
from django.utils.translation import gettext

from pretix.base.services.placeholders import SimpleFunctionalTextPlaceholder
from pretix.multidomain.urlreverse import eventreverse_absolute


def note(url):
    return gettext('You can only resell your ticket through us, from your order page: {url}').format(url=url)


def resale_note(event, order):
    """The line telling the buyer where to resell, in the active language;
    empty while resale is off for the event."""
    if not event.settings.resale_enabled:
        return ''
    return note(eventreverse_absolute(event, 'presale:event.order.open', kwargs={
        'order': order.code, 'secret': order.secret, 'hash': order.email_confirm_secret(),
    }))


def resale_note_sample(event):
    if not event.settings.resale_enabled:
        return ''
    return note(eventreverse_absolute(event, 'presale:event.order.open', kwargs={
        'order': 'F8VVL', 'secret': '6zzjnumtsuxvquqj', 'hash': '0' * 8,
    }))


def placeholders():
    return [SimpleFunctionalTextPlaceholder('resale_note', ['event', 'order'], resale_note, resale_note_sample)]
