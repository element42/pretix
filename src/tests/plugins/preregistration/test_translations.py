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
"""Every text of the preregistration plugin is in the Dutch and German
catalogues, formal and informal: its templates' texts (not those of pretix's
templates they extend) and every text its Python code marks for translation.
The shop's part is also in tests/presale/test_redesign_translations.py."""
import ast
import os

import pytest
from django.utils.translation import trans_real

from pretix.plugins import preregistration

from ...presale.test_redesign_translations import (
    LANGUAGES, Text, _template_texts, in_catalogue,
)

ROOT = os.path.dirname(preregistration.__file__)
TEMPLATES = os.path.join(ROOT, 'templates')
PREFIX = 'pretixplugins/preregistration/'

# django.utils.translation's functions, by the number of leading literal
# arguments each takes: (context?, singular, plural?).
FUNCTIONS = {
    'gettext': (False, False), 'gettext_lazy': (False, False), 'gettext_noop': (False, False),
    'ngettext': (False, True), 'ngettext_lazy': (False, True),
    'pgettext': (True, False), 'pgettext_lazy': (True, False),
    'npgettext': (True, True), 'npgettext_lazy': (True, True),
}


def _string(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _names(tree):
    """The module's local names for django.utils.translation's functions,
    aliases included (`gettext_lazy as _`), and the module's own name for it."""
    names, modules = {}, set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == 'django.utils.translation':
            for alias in node.names:
                if alias.name in FUNCTIONS:
                    names[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == 'django.utils.translation':
                    modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module == 'django.utils':
            for alias in node.names:
                if alias.name == 'translation':
                    modules.add(alias.asname or 'translation')
    return names, modules


def _texts_of(source, where):
    tree = ast.parse(source)
    names, modules = _names(tree)
    texts = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in names:
            function = names[func.id]
        elif (isinstance(func, ast.Attribute) and func.attr in FUNCTIONS and isinstance(func.value, ast.Name)
              and func.value.id in modules):
            function = func.attr
        else:
            continue
        context, plural = FUNCTIONS[function]
        literal = [_string(a) for a in node.args[:1 + context + plural]]
        # A text the code builds (a name, an f-string, a concatenation) cannot
        # be checked here or found by makemessages: it fails instead.
        assert len(literal) == 1 + context + plural and None not in literal, \
            '{}:{}: {} without literal texts'.format(where, node.lineno, function)
        texts.append(Text(literal[context], literal[context + 1] if plural else None,
                          literal[0] if context else None))
    return texts


def python_texts():
    texts = []
    for folder, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in ('migrations', 'templates', '__pycache__')]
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
    assert 'Enable preregistration' in msgids                       # a form label
    assert 'The shop is not live, so the links are not sent.' in msgids   # checks.py
    assert 'Preregistration: {count} link sent.' in msgids         # an ngettext
    assert Text('%(count)s sign-up', '%(count)s sign-ups') in texts  # a blocktrans plural
    assert 'Check before the link time:' in msgids                  # a template
    assert 'Create a first product' not in msgids    # pretix's event/base.html, extended, not followed


def test_the_python_texts_follow_the_imports():
    texts = _texts_of(
        "from django.utils.translation import gettext_lazy as _l, npgettext\n"
        "from django.utils import translation\n"
        "_l('One')\n"
        "npgettext('ctx', '{n} two', '{n} twos', 2)\n"
        "translation.pgettext('ctx', 'Three')\n"
        "other('Not a text')\n", 'probe.py')
    assert texts == [Text('One'), Text('{n} two', '{n} twos', 'ctx'), Text('Three', context='ctx')]


@pytest.mark.parametrize('source', [
    "from django.utils.translation import gettext as _\n_(NAME)\n",
    "from django.utils.translation import gettext as _\n_(f'{x} y')\n",
    "from django.utils.translation import ngettext\nngettext('a', PLURAL, 2)\n",
])
def test_a_text_the_code_builds_fails(source):
    with pytest.raises(AssertionError, match='without literal texts'):
        _texts_of(source, 'probe.py')


@pytest.mark.parametrize('lang', LANGUAGES)
def test_every_plugin_text_is_translated(lang):
    catalogue = trans_real.translation(lang)._catalog
    missing = [t for t in plugin_texts() if not in_catalogue(catalogue, t)]
    assert missing == [], '\n'.join(repr(t) for t in missing)
