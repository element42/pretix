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
#
"""Every text of the resale plugin is in the Dutch and German catalogues,
formal and informal: its templates' texts (not those of pretix's templates
they extend) and every text its Python code marks for translation. The
Dutch texts the spec gives and the owner approved read as given."""
import ast
import os

import pytest
from django.utils.translation import trans_real

from pretix.plugins import resale

from ...presale.test_redesign_translations import (
    LANGUAGES, Text, _template_texts, in_catalogue,
)
from ..preregistration.test_translations import _texts_of

ROOT = os.path.dirname(resale.__file__)
TEMPLATES = os.path.join(ROOT, 'templates')
PREFIX = 'pretixplugins/resale/'

# The spec's Dutch texts (Global Constraints, "Texts given by the spec") and
# Task 11b's texts the owner approved on 2026-12-20, verbatim in nl and
# nl_Informal alike. A template's {% blocktrans %} variable is %(name)s in
# its msgid, where the spec writes {name}. "Back to the shop", "Sold out" and
# "Close" are pretix's or the redesign's texts the resale page uses.
DUTCH = {
    Text('Resell'): 'Verkoop door',
    Text('Offered for resale'): 'Te koop aangeboden',
    Text('Resold'): 'Doorverkocht',
    # The fee line's label, on the order page and invoices (ruling M7).
    Text('Resale charge'): 'Doorverkoopkosten',
    Text('Resale'): 'Doorverkoop',
    # The order page's button to the resale page (owner: not "Ticketswap").
    Text('Resale', context='order page button'): 'Doorverkoop',
    Text('Back to the shop'): 'Terug naar de winkel',
    Text('%(n)s sold'): '%(n)s verkocht',
    Text('%(n)s wanted'): '%(n)s gezocht',
    Text('Create alert'): 'Melding aanmaken',
    Text('Alert created'): 'Melding aangemaakt',
    Text('Sold out'): 'Uitverkocht',
    Text('%(n)s for sale'): '%(n)s te koop',
    Text('Close'): 'Sluiten',
    Text('Choose which tickets you want an email about as soon as someone offers them.'):
        'Kies voor welke tickets je een mail wilt krijgen zodra iemand ze aanbiedt.',
    Text('These tickets are offered by visitors who cannot come themselves. Your cart holds them for you for '
         '%(minutes)s minutes.'):
        'Deze tickets worden aangeboden door bezoekers die zelf niet kunnen. Je winkelwagen houdt ze %(minutes)s '
        'minuten voor je vast.',
    Text('We will email you at %(email)s as soon as a ticket is offered. Everyone with an alert gets that email at '
         'the same time: whoever puts the ticket in their cart first and then checks out gets it.'):
        'We mailen je op %(email)s zodra er een ticket wordt aangeboden. Iedereen met een melding krijgt die mail '
        'tegelijk: wie het ticket als eerste in de winkelwagen legt en vervolgens afrekent, krijgt het.',
    Text('You will also get a confirmation by email, at most once a day, with a link to stop the alert.'):
        'Je krijgt ook een bevestiging per mail, hooguit één per dag, met een link om de melding te stoppen.',
    Text('This page has expired. Please try again.'): 'Deze pagina is verlopen. Probeer het opnieuw.',
}


def python_texts():
    texts = []
    for folder, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in ('migrations', 'templates', 'static', '__pycache__')]
        for name in sorted(files):
            if not name.endswith('.py'):
                continue
            path = os.path.join(folder, name)
            with open(path, encoding='utf-8') as f:
                texts.extend(_texts_of(f.read(), path))
    return texts


def template_texts():
    seen, texts = set(), []
    for folder, dirs, files in os.walk(TEMPLATES):
        for name in sorted(files):
            template = os.path.relpath(os.path.join(folder, name), TEMPLATES)
            texts.extend(_template_texts(template, seen, follow=lambda n: n.startswith(PREFIX)))
    return texts


def plugin_texts():
    return list(dict.fromkeys(t for t in python_texts() + template_texts() if t.msgid.strip()))


def test_the_texts_include_each_kind():
    texts = plugin_texts()
    msgids = {t.msgid for t in texts}
    assert 'Enable resale' in msgids                                # a form label
    assert Text('Resale charge', context='settings label') in texts  # a pgettext
    assert 'Resale: the ticket was sold.' in msgids                 # a log entry
    assert 'This ticket is no longer available.' in msgids          # a view
    assert 'Create alert' in msgids                                 # a template
    assert 'Create a first product' not in msgids    # pretix's event/base.html, extended, not followed


def test_the_resale_page_shows_the_spec_texts():
    texts = set(plugin_texts()) | set(_template_texts('pretixpresale/shop/back_to_shop.html', set()))
    assert [t for t in DUTCH if t not in texts] == []


@pytest.mark.parametrize('lang', LANGUAGES)
def test_every_plugin_text_is_translated(lang):
    catalogue = trans_real.translation(lang)._catalog
    missing = [t for t in plugin_texts() if not in_catalogue(catalogue, t)]
    assert missing == [], '\n'.join(repr(t) for t in missing)


@pytest.mark.parametrize('lang', ['nl', 'nl-informal'])
def test_the_dutch_texts_read_as_given(lang):
    catalogue = trans_real.translation(lang)._catalog
    wrong = {}
    for text, dutch in DUTCH.items():
        key = text.msgid if text.context is None else '%s\x04%s' % (text.context, text.msgid)
        if catalogue.get(key) != dutch:
            wrong[text] = catalogue.get(key)
    assert wrong == {}


def resale_entries():
    """The texts whose catalogue entry is the resale plugin's own.

    Texts it shares with pretix or the preregistration plugin keep the
    entry, and the address, those already had.
    """
    po = os.path.join(ROOT, '..', '..', 'locale', 'de', 'LC_MESSAGES', 'django.po')
    with open(po, encoding='utf-8') as f:
        blocks = f.read().split('\n\n')
    own = set()
    for block in blocks:
        lines = block.split('\n')
        if not any(line.startswith('#: pretix/plugins/resale/') for line in lines):
            continue
        fields, last = {}, None
        for line in lines:
            if line.startswith(('msgctxt ', 'msgid ')):
                last, line = line.split(' ', 1)
                fields[last] = ''
            elif not line.startswith('"'):
                last = None
            if last is not None:
                fields[last] += ast.literal_eval(line)
        own.add((fields['msgid'], fields.get('msgctxt')))
    return [t for t in plugin_texts() if (t.msgid, t.context) in own]


def _msgstrs(catalogue, text):
    key = text.msgid if text.context is None else '%s\x04%s' % (text.context, text.msgid)
    if text.plural is not None:
        return tuple(catalogue.get((key, form)) for form in (0, 1))
    return catalogue.get(key)


# The texts the plugin shows through pretix's hooks and on the resale page
# with its alert pop-up (Task 11b). Their catalogue entries carry the
# plugin's own references, so the formal == informal check covers them.
HOOK_AND_PAGE_TEXTS = [
    # front_page_buttons and the order page's button.
    Text('Resale'),
    Text('Resale', context='order page button'),
    # order_position_actions.
    Text('Resell'),
    Text('Withdraw'),
    # orderposition_blocked_display.
    Text('Resold'),
    # The resale page and its alert pop-up.
    Text('Resale is closed.'),
    Text('Adding a resale ticket replaces the tickets in your cart.'),
    Text('Create alert'),
    Text('Alert created'),
    Text('Choose which tickets you want an email about as soon as someone offers them.'),
    Text('You will also get a confirmation by email, at most once a day, with a link to stop the alert.'),
    Text('We will email you at %(email)s as soon as a ticket is offered. Everyone with an alert gets that '
         'email at the same time: whoever puts the ticket in their cart first and then checks out gets it.'),
    Text('These tickets are offered by visitors who cannot come themselves. Your cart holds them for you '
         'for %(minutes)s minutes.'),
    Text('There are no tickets for resale.'),
]


def test_the_plugins_own_entries_are_found():
    texts = resale_entries()
    assert len(texts) > 80
    assert [t for t in HOOK_AND_PAGE_TEXTS if t not in texts] == []
    # Shared with pretix's own pages: those keep their entries.
    assert Text('Enter your email address.') not in texts
    assert Text('This ticket is blocked.') not in texts


@pytest.mark.parametrize('formal,informal', [('nl', 'nl-informal'), ('de', 'de-informal')])
def test_both_catalogues_address_the_reader_informally(formal, informal):
    # The owner's ruling of 2026-12-21: "je" and "du" everywhere, so the
    # formal catalogue reads exactly as the informal one.
    formal_catalogue = trans_real.translation(formal)._catalog
    informal_catalogue = trans_real.translation(informal)._catalog
    differ = {
        t: (_msgstrs(formal_catalogue, t), _msgstrs(informal_catalogue, t))
        for t in resale_entries()
        if _msgstrs(formal_catalogue, t) != _msgstrs(informal_catalogue, t)
    }
    assert differ == {}
