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
from datetime import datetime

from django_scopes import scopes_disabled
from i18nfield.strings import LazyI18nString

from pretix.base.models import LogEntry
from pretix.base.settings import settings_hierarkey

PREFIX = 'preregistration_'
TAG = 'preregistration'
SENT = 'pretix.plugins.preregistration.sent'
OPENED = 'pretix.plugins.preregistration.opened'
DELETED = 'pretix.plugins.preregistration.deleted'
RESENT = 'pretix.plugins.preregistration.resent'


def setting(event, name):
    """The event's preregistration setting `name`, typed by its default below."""
    return event.settings.get(PREFIX + name)


def start_over(event, quota=None):
    """Preregistration as on an event set up anew from a copy: off, with no
    link time and the sale not opened, so it shows nothing until it is set up;
    the quota is `quota` (a pk) or none. It deletes, and writes only a quota,
    so an event that never used the plugin gets no settings from it."""
    for name in ('enabled', 'links_at', 'opened'):
        event.settings.delete(PREFIX + name)
    if quota is None:
        event.settings.delete(PREFIX + 'quota')
    else:
        event.settings.set(PREFIX + 'quota', quota)


def send_from(event):
    """When the links go out: the link time, or the sale start if that moved
    earlier (sign-up closes then too). None without either."""
    links_at = setting(event, 'links_at')
    if not links_at or not event.presale_start:
        return None
    return min(links_at, event.presale_start)


def phase(event, now_dt):
    """Where the event stands: "off" (switched off, or no sale start or link
    time), "signup" (before the link time), "headstart" (from the link time to
    the sale start) or "open" (from the sale start). An event series is "off":
    a sign-up there would have no date to hold."""
    links_at = setting(event, 'links_at')
    if not setting(event, 'enabled') or event.has_subevents or not event.presale_start or not links_at:
        return 'off'
    # The sale start first: the event's own settings may move it before the
    # link time, and from then on the sale is open.
    if now_dt >= event.presale_start:
        return 'open'
    if now_dt < links_at:
        return 'signup'
    return 'headstart'


def links_sent(event):
    """Whether the event's links have gone out: from then on the link time
    stays. A sign-up's `sent` time says so even when a pass stopped before its
    log entry; the log entry still says so once the sign-ups are deleted."""
    from .models import Preregistration

    with scopes_disabled():
        return (
            Preregistration.objects.filter(event=event, sent__isnull=False).exists()
            or LogEntry.objects.filter(event=event, action_type=SENT).exists()
        )


# The defaults in pretix's languages, formal and informal, as pretix's own
# email texts are.
SUBJECT = LazyI18nString({
    'nl': 'Uw persoonlijke ticketlink voor {event}',
    'nl-informal': 'Je persoonlijke ticketlink voor {event}',
    'de': 'Ihr persönlicher Ticketlink für {event}',
    'de-informal': 'Dein persönlicher Ticketlink für {event}',
    'en': 'Your personal ticket link for {event}',
})
TEXT = LazyI18nString({
    'nl': (
        'Hallo,\n\n'
        'U staat ingeschreven voor de voorregistratie van {event}, en de ticketverkoop is begonnen. '
        'Met uw persoonlijke link koopt u tot {uses} tickets, nog voordat de '
        'verkoop voor iedereen opengaat:\n\n'
        '{url}\n\n'
        'De link is {hours} uur geldig. U kunt in de ticketshop ook de code '
        '{code} invullen.\n\n'
        'Tot ziens!'
    ),
    'nl-informal': (
        'Hallo,\n\n'
        'Je staat ingeschreven voor de voorregistratie van {event}, en de ticketverkoop is begonnen. '
        'Met je persoonlijke link koop je tot {uses} tickets, nog voordat de '
        'verkoop voor iedereen opengaat:\n\n'
        '{url}\n\n'
        'De link is {hours} uur geldig. Je kunt in de ticketshop ook de code '
        '{code} invullen.\n\n'
        'Tot dan!'
    ),
    'de': (
        'Guten Tag,\n\n'
        'Sie sind zur Vorregistrierung für {event} angemeldet, und der Ticketverkauf hat '
        'begonnen. Mit Ihrem persönlichen Link kaufen Sie bis zu {uses} Tickets, '
        'noch bevor der Verkauf für alle öffnet:\n\n'
        '{url}\n\n'
        'Der Link ist {hours} Stunden gültig. Sie können im Ticketshop auch den '
        'Code {code} eingeben.\n\n'
        'Wir freuen uns auf Sie!'
    ),
    'de-informal': (
        'Hallo,\n\n'
        'du bist zur Vorregistrierung für {event} angemeldet, und der Ticketverkauf hat '
        'begonnen. Mit deinem persönlichen Link kaufst du bis zu {uses} Tickets, '
        'noch bevor der Verkauf für alle öffnet:\n\n'
        '{url}\n\n'
        'Der Link ist {hours} Stunden gültig. Du kannst im Ticketshop auch den '
        'Code {code} eingeben.\n\n'
        'Bis dann!'
    ),
    'en': (
        'Hello,\n\n'
        'You have preregistered for {event}, and ticket sales have started. '
        'With your personal link you can buy up to {uses} tickets, before the sale '
        'opens to everyone:\n\n'
        '{url}\n\n'
        'The link is valid for {hours} hours. You can also enter the code {code} '
        'in the ticket shop.\n\n'
        'See you there!'
    ),
})
TEXT_RESERVED = LazyI18nString({
    'nl': (
        'Hallo,\n\n'
        'U staat ingeschreven voor de voorregistratie van {event}, en de ticketverkoop is begonnen. '
        'Voor u liggen {uses} tickets klaar, die u met uw persoonlijke link koopt, nog voordat de '
        'verkoop voor iedereen opengaat:\n\n'
        '{url}\n\n'
        'We houden ze voor u vast tot de verkoop voor iedereen opengaat. De link is {hours} uur '
        'geldig. U kunt in de ticketshop ook de code {code} invullen.\n\n'
        'Tot ziens!'
    ),
    'nl-informal': (
        'Hallo,\n\n'
        'Je staat ingeschreven voor de voorregistratie van {event}, en de ticketverkoop is begonnen. '
        'Voor jou liggen {uses} tickets klaar, die je met je persoonlijke link koopt, nog voordat de '
        'verkoop voor iedereen opengaat:\n\n'
        '{url}\n\n'
        'We houden ze voor je vast tot de verkoop voor iedereen opengaat. De link is {hours} uur '
        'geldig. Je kunt in de ticketshop ook de code {code} invullen.\n\n'
        'Tot dan!'
    ),
    'de': (
        'Guten Tag,\n\n'
        'Sie sind zur Vorregistrierung für {event} angemeldet, und der Ticketverkauf hat '
        'begonnen. Für Sie liegen {uses} Tickets bereit, die Sie mit Ihrem persönlichen Link '
        'kaufen, noch bevor der Verkauf für alle öffnet:\n\n'
        '{url}\n\n'
        'Wir halten sie für Sie zurück, bis der Verkauf für alle öffnet. Der Link ist {hours} '
        'Stunden gültig. Sie können im Ticketshop auch den Code {code} eingeben.\n\n'
        'Wir freuen uns auf Sie!'
    ),
    'de-informal': (
        'Hallo,\n\n'
        'du bist zur Vorregistrierung für {event} angemeldet, und der Ticketverkauf hat '
        'begonnen. Für dich liegen {uses} Tickets bereit, die du mit deinem persönlichen Link '
        'kaufst, noch bevor der Verkauf für alle öffnet:\n\n'
        '{url}\n\n'
        'Wir halten sie für dich zurück, bis der Verkauf für alle öffnet. Der Link ist {hours} '
        'Stunden gültig. Du kannst im Ticketshop auch den Code {code} eingeben.\n\n'
        'Bis dann!'
    ),
    'en': (
        'Hello,\n\n'
        'You have preregistered for {event}, and ticket sales have started. '
        '{uses} tickets are waiting for you, to buy with your personal link before the sale '
        'opens to everyone:\n\n'
        '{url}\n\n'
        'We hold them for you until the sale opens to everyone. The link is valid for {hours} '
        'hours. You can also enter the code {code} in the ticket shop.\n\n'
        'See you there!'
    ),
})
# A link sent once the public sale is open, because a pass was missed or the
# sale start moved earlier: it holds nothing and opens nothing early.
TEXT_OPEN = LazyI18nString({
    'nl': (
        'Hallo,\n\n'
        'U staat ingeschreven voor de voorregistratie van {event}. De ticketverkoop voor {event} '
        'is open, en met uw persoonlijke link koopt u tot {uses} tickets:\n\n'
        '{url}\n\n'
        'De link is {hours} uur geldig. U kunt in de ticketshop ook de code '
        '{code} invullen.\n\n'
        'Tot ziens!'
    ),
    'nl-informal': (
        'Hallo,\n\n'
        'Je staat ingeschreven voor de voorregistratie van {event}. De ticketverkoop voor {event} '
        'is open, en met je persoonlijke link koop je tot {uses} tickets:\n\n'
        '{url}\n\n'
        'De link is {hours} uur geldig. Je kunt in de ticketshop ook de code '
        '{code} invullen.\n\n'
        'Tot dan!'
    ),
    'de': (
        'Guten Tag,\n\n'
        'Sie sind zur Vorregistrierung für {event} angemeldet. Der Ticketverkauf für {event} '
        'ist geöffnet, und mit Ihrem persönlichen Link kaufen Sie bis zu {uses} Tickets:\n\n'
        '{url}\n\n'
        'Der Link ist {hours} Stunden gültig. Sie können im Ticketshop auch den '
        'Code {code} eingeben.\n\n'
        'Wir freuen uns auf Sie!'
    ),
    'de-informal': (
        'Hallo,\n\n'
        'du bist zur Vorregistrierung für {event} angemeldet. Der Ticketverkauf für {event} '
        'ist geöffnet, und mit deinem persönlichen Link kaufst du bis zu {uses} Tickets:\n\n'
        '{url}\n\n'
        'Der Link ist {hours} Stunden gültig. Du kannst im Ticketshop auch den '
        'Code {code} eingeben.\n\n'
        'Bis dann!'
    ),
    'en': (
        'Hello,\n\n'
        'You have preregistered for {event}. The ticket sale for {event} is open, and with '
        'your personal link you can buy up to {uses} tickets:\n\n'
        '{url}\n\n'
        'The link is valid for {hours} hours. You can also enter the code {code} '
        'in the ticket shop.\n\n'
        'See you there!'
    ),
})

settings_hierarkey.add_default(PREFIX + 'enabled', False, bool)
settings_hierarkey.add_default(PREFIX + 'links_at', None, datetime)
settings_hierarkey.add_default(PREFIX + 'quota', None, int)
settings_hierarkey.add_default(PREFIX + 'uses', 4, int)
settings_hierarkey.add_default(PREFIX + 'hours', 48, int)
settings_hierarkey.add_default(PREFIX + 'reserve', 0, int)
settings_hierarkey.add_default(PREFIX + 'opened', None, datetime)
settings_hierarkey.add_default(PREFIX + 'subject', SUBJECT, LazyI18nString)
settings_hierarkey.add_default(PREFIX + 'text', TEXT, LazyI18nString)
settings_hierarkey.add_default(PREFIX + 'text_reserved', TEXT_RESERVED, LazyI18nString)
settings_hierarkey.add_default(PREFIX + 'text_open', TEXT_OPEN, LazyI18nString)
