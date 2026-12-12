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
A font registered for the web pages only, with no TrueType file (as the shop's
plugin registers its WOFF2 font), is left out of the fonts for PDFs: tickets,
badges and the layout editor render without it instead of failing.
"""
import pytest

from pretix.base.pdf import Renderer
from pretix.presale.style import get_fonts, register_fonts

WEB_ONLY = {"regular": {"woff2": "fonts/web-only.woff2"}, "bold": {"woff2": "fonts/web-only.woff2"}, "sample": "Aa"}


@pytest.fixture
def web_only_font():
    def fonts(sender, **kwargs):
        return {"Web Only": WEB_ONLY}

    register_fonts.connect(fonts, dispatch_uid="test-web-only-font")
    yield
    register_fonts.disconnect(dispatch_uid="test-web-only-font")


@pytest.fixture
def fonts_not_yet_registered():
    # Renderer registers its fonts once per process; a test that already
    # rendered a PDF has set the flag, which would skip the code under test.
    had = "_fonts_registered" in Renderer.__dict__
    if had:
        del Renderer._fonts_registered
    yield
    if had:
        Renderer._fonts_registered = True


def test_web_only_font_stays_on_the_web(web_only_font):
    assert "Web Only" in get_fonts(None)


def test_web_only_font_is_not_offered_for_pdfs(web_only_font):
    assert "Web Only" not in get_fonts(None, pdf_support_required=True)


def test_pdf_fonts_register_beside_a_web_only_font(web_only_font, fonts_not_yet_registered):
    Renderer._register_fonts(None)
    assert Renderer._fonts_registered
