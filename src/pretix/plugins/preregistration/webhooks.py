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
"""The two moments the owner hears about (spec, goal 6): the links sent and
the public sale opened, as webhook events whose payload carries a ready
``message``, in the event's default language, for a notifier such as ntfy."""
from django.utils.translation import gettext, gettext_lazy as _, ngettext

from pretix.api.webhooks import WebhookEvent
from pretix.base.i18n import language

from .settings import OPENED, SENT


def sent_message(count):
    return ngettext('Preregistration: {count} link sent', 'Preregistration: {count} links sent',
                    count).format(count=count)


class PreregistrationWebhookEvent(WebhookEvent):
    def __init__(self, action_type, verbose_name, message):
        super().__init__()
        self._action_type = action_type
        self._verbose_name = verbose_name
        self._message = message

    @property
    def action_type(self):
        return self._action_type

    @property
    def verbose_name(self):
        return self._verbose_name

    def build_payload(self, logentry):
        event = logentry.event
        if not event:
            # Deleted since (its log entries keep no event): dropped, as pretix
            # does for its own event webhooks.
            return None
        data = logentry.parsed_data
        with language(event.settings.locale, event.settings.region):
            message = self._message(data)
        return {
            'notification_id': logentry.pk,
            'organizer': event.organizer.slug,
            'event': event.slug,
            'action': logentry.action_type,
            **({'count': data['count']} if 'count' in data else {}),
            'message': message,
        }


def webhook_events():
    return [
        PreregistrationWebhookEvent(SENT, _('Preregistration: links sent'),
                                    lambda data: sent_message(data.get('count', 0))),
        PreregistrationWebhookEvent(OPENED, _('Preregistration: public sale opened'),
                                    lambda data: gettext('Public sale open')),
    ]
