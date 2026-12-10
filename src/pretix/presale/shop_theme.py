#
# This file is part of pretix (Community Edition).
#
# Copyright (C) 2014-2020 Raphael Michel and contributors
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
# warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU Affero General Public License for more
# details.
#
# You should have received a copy of the GNU Affero General Public License along with this program. If not, see
# <https://www.gnu.org/licenses/>.
#
"""
The shop's theme: the design settings of an event or organiser as the CSS
variables that the shop's stylesheet (``pretixpresale/shop/shop.css``) reads.

- ``--shop-primary``: pretix's primary colour;
- ``--shop-bg``: pretix's page background colour;
- ``--shop-radius``: ``1rem``, or ``0`` without round edges;
- ``--shop-font``: pretix's font, with its ``@font-face`` rules;
- ``--shop-bg-image``: the background image, or ``none``.

The shop is dark only, with white text. pretix's colour defaults belong to its
light frame (a light grey page, a purple accent), so a colour still at its
default is left out and the shop's own colours apply. A page colour that
white text cannot be read on (below 4.5:1) is left out as well.

The background's style is a class on the page, ``shop-bg-darkened`` or
``shop-bg-blurred``; ``shop_theme_context`` gives the templates the class and
the stylesheet's address, whose ``v`` changes with the values.
"""
import hashlib
import json
import re

from django.core.files import File

from pretix.base.models import Event
from pretix.base.settings import DEFAULTS
from pretix.helpers.templatetags.thumb import thumb
from pretix.multidomain.urlreverse import eventreverse
from pretix.presale.style import get_font_stylesheet, get_fonts

# Bump when the stylesheet's form changes, so browsers fetch it again.
FORMAT = 1
# The background is scaled to fit in this box: large enough for a desktop.
BACKGROUND_SIZE = '1920x1920'
BACKGROUND_STYLES = ('darkened', 'blurred')
FALLBACK_FONTS = 'ui-sans-serif, system-ui, sans-serif'

_HEX_COLOUR = re.compile(r'^#[0-9a-fA-F]{6}$')
_SAFE = re.compile(r'[A-Za-z0-9 \-_./:?=&%~+,@*#]')


def css_string(value: str) -> str:
    """A CSS string in double quotes, every character outside a safe set escaped as a hex code."""
    return '"' + ''.join(c if _SAFE.fullmatch(c) else '\\%x ' % ord(c) for c in value) + '"'


def css_url(value: str) -> str:
    return 'url(%s)' % css_string(value)


def _contrast_with_white(colour: str) -> float:
    def linear(channel):
        c = int(channel, 16) / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(colour[i:i + 2]) for i in (1, 3, 5))
    return 1.05 / (0.2126 * r + 0.7152 * g + 0.0722 * b + 0.05)


def _chosen_colour(settings, key):
    """The colour set for ``key``, or None while it is pretix's default."""
    value = settings.get(key)
    if not value or not _HEX_COLOUR.match(value) or value.lower() == DEFAULTS[key]['default'].lower():
        return None
    return value


def background_style(settings) -> str:
    style = settings.get('shop_background_style')
    return style if style in BACKGROUND_STYLES else BACKGROUND_STYLES[0]


def _font(obj):
    """The chosen font, or None for pretix's default or a font no plugin provides."""
    font = obj.settings.get('primary_font')
    if not font or font == DEFAULTS['primary_font']['default']:
        return None
    return font if font in get_fonts(obj if isinstance(obj, Event) else None) else None


def shop_theme_values(obj) -> dict:
    """The settings the stylesheet is made of, as stored: cheap to read on every page."""
    s = obj.settings
    return {
        'primary_color': s.get('primary_color'),
        'theme_color_background': s.get('theme_color_background'),
        'theme_round_borders': s.get('theme_round_borders', as_type=bool),
        'primary_font': s.get('primary_font'),
        'shop_background_image': s.get('shop_background_image', as_type=str) or '',
        'shop_background_style': background_style(s),
    }


def shop_theme_css(obj) -> str:
    s = obj.settings
    rules = []
    variables = []

    primary = _chosen_colour(s, 'primary_color')
    if primary:
        variables.append(('--shop-primary', primary))
    page = _chosen_colour(s, 'theme_color_background')
    if page and _contrast_with_white(page) >= 4.5:
        variables.append(('--shop-bg', page))
    variables.append(('--shop-radius', '1rem' if s.get('theme_round_borders', as_type=bool) else '0'))

    font = _font(obj)
    if font:
        rules.append(get_font_stylesheet(
            font,
            event=obj if isinstance(obj, Event) else None,
            organizer=obj.organizer if isinstance(obj, Event) else obj,
            absolute=False,
        ))
        variables.append(('--shop-font', '%s, %s' % (css_string(font), FALLBACK_FONTS)))

    image = s.get('shop_background_image', as_type=File) if s.get('shop_background_image', as_type=str) else None
    variables.append(('--shop-bg-image', css_url(thumb(image, BACKGROUND_SIZE)) if image else 'none'))

    rules.append(':root {\n%s\n}' % '\n'.join('    %s: %s;' % v for v in variables))
    return '\n'.join(rules) + '\n'


def shop_theme_context(obj) -> dict:
    """What the shop's frame needs: the stylesheet's address and the background."""
    values = shop_theme_values(obj)
    version = hashlib.sha256(json.dumps([FORMAT, values], sort_keys=True).encode()).hexdigest()[:16]
    name = 'presale:event.shop.theme.css' if isinstance(obj, Event) else 'presale:organizer.shop.theme.css'
    return {
        'css_url': '%s?v=%s' % (eventreverse(obj, name), version),
        'background_style': values['shop_background_style'],
        'background_image': bool(values['shop_background_image']),
    }
