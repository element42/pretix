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
# warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU Affero General Public License for more
# details.
#
# You should have received a copy of the GNU Affero General Public License along with this program. If not, see
# <https://www.gnu.org/licenses/>.
#
"""
Every text the redesigned shop shows is in the Dutch and German catalogues,
formal and informal: the texts of the redesigned pages and of every template
they include or extend, the shop's scripts' words (which reach them through
the templates' data attributes), and the texts the redesign added in Python.
A text counts as translated when the compiled catalogue holds it, so a word
spelled the same in both languages ("Status") is no gap.
"""
import re
from typing import NamedTuple, Optional

import pytest
from django.template import loader
from django.template.base import Lexer, TokenType
from django.utils import translation
from django.utils.translation import trans_real

from .test_redesign_frames import REDESIGNED

# The resale plugin's pages: their texts are translated in the resale build's last task, which empties
# this set.
UNTRANSLATED_YET = {
    "pretixplugins/resale/offer.html",
    "pretixplugins/resale/page.html",
    "pretixplugins/resale/stop.html",
}

# Templates the redesigned pages render from Python rather than include.
RENDERED = {
    "pretixpresale/event/checkout_payment_form_default.html",
    "pretixplugins/banktransfer/checkout_payment_form.html",
    "pretixplugins/banktransfer/fragment_bank_details.html",
    "pretixplugins/banktransfer/pending.html",
    # The preregistration plugin's blocks on the event page.
    "pretixplugins/preregistration/signup_block.html",
    "pretixplugins/preregistration/notice_block.html",
}

# Texts the redesign added or uses anew in Python (forms, views, shop_products).
PYTHON = [
    "Background image",
    "Shown behind the pages of the shop. An event uses the organizer's image unless it has its own. "
    "We recommend a picture at least 1920 pixels wide, without small details. "
    "Without an image, the page is near-black.",
    "Background style",
    "The image as it is, darkened",
    "The image blurred into the page",
    "You need to check all checkboxes on the bottom of the page.",
    "While trying to place your order, we noticed that the order total has changed. Either one of the prices "
    "changed just now, or a gift card you used has been used in the meantime. Please check the prices below "
    "and try again.",
    "Enter a voucher code below to buy this product.",
    "Not available yet.",
    "Not available any more.",
    "Sold out",
    "Fully booked",
    "Reserved",
    "Your reservation has expired and your tickets were released. Select your tickets again to start over.",
    "You did not select any products.",
    "We've added you to the waiting list. We will send an email to {email} as soon as you can order.",
    "Show the taxes included in gross prices",
    "Shows under each gross price in the product list which taxes it includes, with their rate and name. "
    "Net prices always show the taxes that come on top.",
    # The preregistration plugin's sign-up on the event page.
    "Enter your email address.",
    "You are signed up. We will email you a personal link before the public sale.",
    "Signing up has closed.",
]

LANGUAGES = ["nl", "nl-informal", "de", "de-informal"]


class Text(NamedTuple):
    msgid: str
    plural: Optional[str] = None
    context: Optional[str] = None


def _literal(bit):
    bit = bit.split("|")[0]
    if len(bit) >= 2 and bit[0] == bit[-1] and bit[0] in "\"'":
        return bit[1:-1].replace("\\" + bit[0], bit[0])
    return None


UNDERSCORE = re.compile(r"""_\(\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\s*\)""")


def _block(tokens, start):
    # A {% blocktrans %} body as Django's BlockTranslateNode builds its msgid:
    # text with % doubled, a variable as %(name)s, trimmed if asked.
    bits = tokens[start].split_contents()
    trimmed = "trimmed" in bits
    context = None
    if "context" in bits:
        context = _literal(bits[bits.index("context") + 1])
    parts = {"singular": [], "plural": []}
    current = "singular"
    i = start + 1
    while True:
        token = tokens[i]
        if token.token_type == TokenType.BLOCK:
            name = token.contents.split()[0]
            if name == "plural":
                current = "plural"
            elif name in ("endblocktrans", "endblocktranslate"):
                break
        elif token.token_type == TokenType.TEXT:
            parts[current].append(token.contents.replace("%", "%%"))
        elif token.token_type == TokenType.VAR:
            parts[current].append("%%(%s)s" % token.contents)
        i += 1

    def build(chunks):
        msg = "".join(chunks)
        return translation.trim_whitespace(msg) if trimmed else msg

    plural = build(parts["plural"]) if parts["plural"] else None
    return Text(build(parts["singular"]), plural, context), i


def _template_texts(name, seen, follow=None, root=True):
    """The texts of template `name` and of the templates it includes or
    extends, those for which `follow(name)` holds when given."""
    if name in seen or (follow is not None and not root and not follow(name)):
        return []
    seen.add(name)
    path = loader.get_template(name).origin.name
    with open(path, encoding="utf-8") as f:
        tokens = Lexer(f.read()).tokenize()
    texts = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token.token_type in (TokenType.BLOCK, TokenType.VAR):
            for match in UNDERSCORE.finditer(token.contents):
                texts.append(Text(_literal(match.group(1))))
        if token.token_type == TokenType.BLOCK:
            bits = token.split_contents()
            tag = bits[0]
            if tag in ("trans", "translate") and len(bits) > 1:
                msgid = _literal(bits[1])
                if msgid is not None:
                    context = _literal(bits[bits.index("context") + 1]) if "context" in bits else None
                    texts.append(Text(msgid, context=context))
            elif tag in ("blocktrans", "blocktranslate"):
                text, i = _block(tokens, i)
                texts.append(text)
            elif tag in ("include", "extends") and len(bits) > 1:
                included = _literal(bits[1])
                if included is not None:
                    texts.extend(_template_texts(included, seen, follow, root=False))
        i += 1
    return texts


def redesign_texts():
    seen = set()
    texts = []
    for name in sorted((REDESIGNED - UNTRANSLATED_YET) | RENDERED):
        texts.extend(_template_texts(name, seen))
    texts.extend(Text(msgid) for msgid in PYTHON)
    return list(dict.fromkeys(t for t in texts if t.msgid.strip()))


def in_catalogue(catalogue, text):
    key = text.msgid if text.context is None else "%s\x04%s" % (text.context, text.msgid)
    if text.plural is not None:
        # Every plural form: Dutch and German have two.
        return all(catalogue.get((key, form)) for form in (0, 1))
    return bool(catalogue.get(key))


def test_the_texts_include_the_shops_own_partials():
    msgids = {t.msgid for t in redesign_texts()}
    # From shop/product.html, which the event page includes, and a view.
    assert "Add me to the waiting list" in msgids
    assert "Proceed to checkout" in msgids
    assert "You did not select any products." in msgids


@pytest.mark.parametrize("lang", LANGUAGES)
def test_every_redesign_text_is_translated(lang):
    catalogue = trans_real.translation(lang)._catalog
    missing = [t for t in redesign_texts() if not in_catalogue(catalogue, t)]
    assert missing == [], "\n".join(repr(t) for t in missing)
