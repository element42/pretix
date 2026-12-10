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
from django import template
from django.conf import settings

register = template.Library()


@register.filter
def human_readable_locale(value):
    if not value:
        return ''
    return dict(settings.LANGUAGES).get(value, '')


# The flag that stands for a language in the shop's language menu, from
# flag-icons (vendored in pretixpresale/shop/vendor/flag-icons/). A language
# without a country of its own takes its region's flag: Catalan Catalonia's,
# Galician Galicia's, Basque the Basque Country's, Arabic the Arab League's;
# Latin American Spanish takes Mexico's, flag-icons having none for the region.
LANGUAGE_FLAGS = {
    'en': 'gb', 'de': 'de', 'nl': 'nl', 'fr': 'fr', 'es': 'es', 'it': 'it',
    'pt-pt': 'pt', 'pt-br': 'br', 'da': 'dk', 'sv': 'se', 'nb-no': 'no',
    'fi': 'fi', 'pl': 'pl', 'cs': 'cz', 'sk': 'sk', 'hr': 'hr', 'hu': 'hu',
    'ro': 'ro', 'el': 'gr', 'ru': 'ru', 'uk': 'ua', 'tr': 'tr', 'ja': 'jp',
    'zh-hans': 'cn', 'zh-hant': 'tw', 'th': 'th', 'id': 'id', 'he': 'il',
    'lv': 'lv', 'eu': 'es-pv', 'ca': 'es-ct', 'gl': 'es-ga', 'ar': 'arab',
    'es-419': 'mx',
}


@register.filter
def language_flag(code):
    """The static path of the flag for a language code, or '' if it has none."""
    flag = LANGUAGE_FLAGS.get((code or '').removesuffix('-informal'))
    return f'pretixpresale/shop/vendor/flag-icons/4x3/{flag}.svg' if flag else ''
