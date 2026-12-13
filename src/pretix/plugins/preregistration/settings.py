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

from i18nfield.strings import LazyI18nString

from pretix.base.settings import settings_hierarkey

PREFIX = 'preregistration_'
TAG = 'preregistration'
SENT = 'pretix.plugins.preregistration.sent'
OPENED = 'pretix.plugins.preregistration.opened'

SUBJECT = LazyI18nString({
    'nl': 'Je persoonlijke ticketlink voor {event}',
    'en': 'Your personal ticket link for {event}',
    'de': 'Dein persönlicher Ticketlink für {event}',
})
TEXT = LazyI18nString({
    'nl': (
        'Hallo,\n\n'
        'Je staat ingeschreven voor de voorregistratie van {event}, en de ticketverkoop is begonnen. '
        'Met je persoonlijke link koop je tot {uses} tickets, nog voordat de '
        'verkoop voor iedereen opengaat:\n\n'
        '{url}\n\n'
        'De link is {hours} uur geldig. Je kunt in de ticketshop ook de code '
        '{code} invullen.\n\n'
        'Tot dan!'
    ),
    'en': (
        'Hello,\n\n'
        'You are signed up for the preregistration for {event}, and ticket sales have started. '
        'With your personal link you can buy up to {uses} tickets, before the sale '
        'opens to everyone:\n\n'
        '{url}\n\n'
        'The link is valid for {hours} hours. You can also enter the code {code} '
        'in the ticket shop.\n\n'
        'See you there!'
    ),
    'de': (
        'Hallo,\n\n'
        'du bist für die Vorregistrierung für {event} angemeldet, und der Ticketverkauf hat '
        'begonnen. Mit deinem persönlichen Link kaufst du bis zu {uses} Tickets, '
        'noch bevor der Verkauf für alle öffnet:\n\n'
        '{url}\n\n'
        'Der Link ist {hours} Stunden gültig. Du kannst im Ticketshop auch den '
        'Code {code} eingeben.\n\n'
        'Bis dann!'
    ),
})
TEXT_RESERVED = LazyI18nString({
    'nl': (
        'Hallo,\n\n'
        'Je staat ingeschreven voor de voorregistratie van {event}, en de ticketverkoop is begonnen. '
        'Voor jou liggen {uses} tickets klaar, die je met je persoonlijke link koopt, nog voordat de '
        'verkoop voor iedereen opengaat:\n\n'
        '{url}\n\n'
        'We houden ze {hours} uur voor je vast, zo lang als de link geldig is. Je kunt in de '
        'ticketshop ook de code {code} invullen.\n\n'
        'Tot dan!'
    ),
    'en': (
        'Hello,\n\n'
        'You are signed up for the preregistration for {event}, and ticket sales have started. '
        '{uses} tickets are waiting for you, to buy with your personal link before the sale '
        'opens to everyone:\n\n'
        '{url}\n\n'
        'We hold them for you for {hours} hours, as long as the link is valid. You can also '
        'enter the code {code} in the ticket shop.\n\n'
        'See you there!'
    ),
    'de': (
        'Hallo,\n\n'
        'du bist für die Vorregistrierung für {event} angemeldet, und der Ticketverkauf hat '
        'begonnen. Für dich liegen {uses} Tickets bereit, die du mit deinem persönlichen Link '
        'kaufst, noch bevor der Verkauf für alle öffnet:\n\n'
        '{url}\n\n'
        'Wir halten sie {hours} Stunden für dich zurück, so lange der Link gültig ist. Du '
        'kannst im Ticketshop auch den Code {code} eingeben.\n\n'
        'Bis dann!'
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
