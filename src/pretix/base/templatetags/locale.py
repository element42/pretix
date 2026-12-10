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


# The country whose flag stands for a language in the shop's language menu
# (files in pretixbase/img/flags/; Basque has its own). Catalan, Galician and
# Arabic get none: ca.png, gl.png and ar.png are Canada, Greenland and
# Argentina. The menu shows a language's name either way.
LANGUAGE_FLAGS = {
    'en': 'gb', 'de': 'de', 'nl': 'nl', 'fr': 'fr', 'es': 'es', 'it': 'it',
    'pt-pt': 'pt', 'pt-br': 'br', 'da': 'dk', 'sv': 'se', 'nb-no': 'no',
    'fi': 'fi', 'pl': 'pl', 'cs': 'cz', 'sk': 'sk', 'hr': 'hr', 'hu': 'hu',
    'ro': 'ro', 'el': 'gr', 'ru': 'ru', 'uk': 'ua', 'tr': 'tr', 'ja': 'jp',
    'zh-hans': 'cn', 'zh-hant': 'tw', 'th': 'th', 'id': 'id', 'he': 'il',
    'lv': 'lv', 'eu': 'basque',
}


@register.filter
def language_flag(code):
    """The static path of the flag for a language code, or '' if it has none."""
    country = LANGUAGE_FLAGS.get((code or '').removesuffix('-informal'))
    return f'pretixbase/img/flags/{country}.png' if country else ''
