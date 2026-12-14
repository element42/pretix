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

SINGULAR = {'_', 'gettext', 'gettext_lazy', 'gettext_noop'}
PLURAL = {'ngettext', 'ngettext_lazy'}
CONTEXT = {'pgettext', 'pgettext_lazy'}


def _string(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def python_texts():
    texts = []
    for folder, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in ('migrations', 'templates', '__pycache__')]
        for name in sorted(files):
            if not name.endswith('.py'):
                continue
            with open(os.path.join(folder, name), encoding='utf-8') as f:
                tree = ast.parse(f.read())
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, 'attr', None)
                args = [_string(a) for a in node.args]
                if func in SINGULAR and args and args[0]:
                    texts.append(Text(args[0]))
                elif func in PLURAL and len(args) > 1 and args[0]:
                    texts.append(Text(args[0], args[1]))
                elif func in CONTEXT and len(args) > 1 and args[1]:
                    texts.append(Text(args[1], context=args[0]))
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
    assert any(t.plural for t in texts)                             # a blocktrans plural
    assert 'Check before the link time:' in msgids                  # a template
    assert 'Create a first product' not in msgids    # pretix's event/base.html, extended, not followed


@pytest.mark.parametrize('lang', LANGUAGES)
def test_every_plugin_text_is_translated(lang):
    catalogue = trans_real.translation(lang)._catalog
    missing = [t for t in plugin_texts() if not in_catalogue(catalogue, t)]
    assert missing == [], '\n'.join(repr(t) for t in missing)
