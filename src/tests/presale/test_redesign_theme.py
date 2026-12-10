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
The shop's theme: pretix's design settings and the background settings as CSS
variables (``shop-theme.css``), and the background's style as a class on the
page. The organiser sets the background; an event inherits it until it is
unlocked in the event's settings.
"""
import io
import re

from bs4 import BeautifulSoup
from django.core.files import File
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from PIL import Image
from tests.base import SoupTestMixin, extract_form_fields
from tests.presale.test_event import EventTestMixin

from pretix.helpers.templatetags.thumb import thumb
from pretix.presale.shop_theme import BACKGROUND_SIZE, css_url
from pretix.presale.style import register_fonts


def png(colour="red"):
    out = io.BytesIO()
    Image.new("RGB", (40, 20), colour).save(out, "PNG")
    return out.getvalue()


def store_image(name, colour="khaki"):
    return "file://" + default_storage.save(name, ContentFile(png(colour)))


def background_of(obj):
    """The url() the stylesheet should name for an object's own image."""
    return css_url(thumb(obj.settings.get("shop_background_image", as_type=File), BACKGROUND_SIZE))


def variables(css):
    """The ``:root`` variables of a stylesheet, by name."""
    root = re.search(r":root\s*\{(.*?)\}", css, re.S)
    return dict(re.findall(r"(--[\w-]+):\s*([^;]+);", root.group(1))) if root else {}


class ThemeTest(EventTestMixin, SoupTestMixin, TestCase):
    def page(self):
        r = self.client.get(f"/{self.orga.slug}/{self.event.slug}/resend/")
        return BeautifulSoup(r.content, "lxml")

    def stylesheet_url(self):
        link = self.page().select_one('link[rel="stylesheet"][href*="shop-theme.css"]')
        assert link is not None
        return link["href"]

    def event_css(self):
        r = self.client.get(self.stylesheet_url())
        assert r.status_code == 200 and r["Content-Type"].startswith("text/css")
        return r.content.decode()

    def test_organizer_background_applies_to_event(self):
        self.orga.settings.set("shop_background_image", store_image("pub/ccc/sand.png"))
        image = variables(self.event_css())["--shop-bg-image"]
        assert image.startswith('url("') and image == background_of(self.orga)

    def test_event_background_overrides_organizer(self):
        self.orga.settings.set("shop_background_image", store_image("pub/ccc/sand.png"))
        self.event.settings.set("shop_background_image", store_image("pub/ccc/30c3/stage.png", "blue"))
        image = variables(self.event_css())["--shop-bg-image"]
        assert image == background_of(self.event) and image != background_of(self.orga)

    def test_without_an_image_there_is_none(self):
        assert variables(self.event_css())["--shop-bg-image"] == "none"
        assert self.page().select_one(".shop-backdrop") is None

    def test_body_class_follows_style(self):
        self.orga.settings.set("shop_background_image", store_image("pub/ccc/sand.png"))
        doc = self.page()
        assert "shop-bg-darkened" in doc.body["class"]
        backdrop = doc.select_one("body > .shop-backdrop")
        assert backdrop is not None and backdrop["aria-hidden"] == "true"
        self.orga.settings.set("shop_background_style", "blurred")
        classes = self.page().body["class"]
        assert "shop-bg-blurred" in classes and "shop-bg-darkened" not in classes

    def test_theme_css_has_chosen_font_face(self):
        def fonts(sender, **kwargs):
            return {"Space Grotesk": {"regular": {"woff2": "fonts/space-grotesk.woff2"}, "sample": "Aa"}}

        register_fonts.connect(fonts, dispatch_uid="test-redesign-theme-font")
        try:
            self.event.settings.set("primary_font", "Space Grotesk")
            css = self.event_css()
        finally:
            register_fonts.disconnect(dispatch_uid="test-redesign-theme-font")
        assert re.search(r'@font-face\s*\{[^}]*font-family:\s*"Space Grotesk"', css)
        assert "space-grotesk.woff2" in css
        assert variables(css)["--shop-font"].startswith('"Space Grotesk"')

    def test_default_font_leaves_the_shop_font(self):
        css = self.event_css()
        assert "@font-face" not in css and "--shop-font" not in variables(css)

    def test_round_borders_set_the_radius(self):
        assert variables(self.event_css())["--shop-radius"] == "1rem"
        self.event.settings.set("theme_round_borders", False)
        assert variables(self.event_css())["--shop-radius"] == "0"

    def test_theme_url_changes_with_values(self):
        first = self.stylesheet_url()
        assert re.search(r"\?v=\w+$", first)
        assert self.stylesheet_url() == first
        self.event.settings.set("shop_background_style", "blurred")
        second = self.stylesheet_url()
        self.event.settings.set("primary_color", "#123456")
        assert len({first, second, self.stylesheet_url()}) == 3

    def test_theme_css_is_cached_for_an_hour(self):
        r = self.client.get(self.stylesheet_url())
        assert r["Cache-Control"] == "public, max-age=3600"

    def test_pretix_default_colours_keep_the_shop_dark(self):
        # pretix's defaults (a light grey page, a purple accent) are for its
        # light frame: an unset shop stays near-black and white.
        css_vars = variables(self.event_css())
        assert "--shop-bg" not in css_vars and "--shop-primary" not in css_vars

    def test_chosen_dark_colours_are_used(self):
        self.orga.settings.set("theme_color_background", "#101820")
        self.orga.settings.set("primary_color", "#e0b040")
        css_vars = variables(self.event_css())
        assert css_vars["--shop-bg"] == "#101820" and css_vars["--shop-primary"] == "#e0b040"

    def test_a_light_background_colour_is_not_used(self):
        # White text stays readable: the frame ignores a background white text
        # cannot be read on (less than 4.5:1).
        self.orga.settings.set("theme_color_background", "#ffffff")
        assert "--shop-bg" not in variables(self.event_css())

    def test_image_url_is_escaped_in_the_stylesheet(self):
        # A file that is no image keeps its uploaded name in the url.
        assert css_url('/media/pub/a");}body{color:red;/*.png') == \
            'url("/media/pub/a\\22 \\29 \\3b \\7d body\\7b color:red\\3b /*.png")'
        assert css_url("/media/pub/b\nc\\d.png") == 'url("/media/pub/b\\a c\\5c d.png")'

    def test_organizer_has_its_own_stylesheet(self):
        self.orga.settings.set("shop_background_image", store_image("pub/ccc/sand.png"))
        self.event.settings.set("shop_background_image", store_image("pub/ccc/30c3/stage.png", "blue"))
        r = self.client.get(f"/{self.orga.slug}/shop-theme.css")
        assert r.status_code == 200
        assert variables(r.content.decode())["--shop-bg-image"] == background_of(self.orga)


class ThemeSettingsTest(EventTestMixin, SoupTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.client.login(email="dummy@dummy.dummy", password="dummy")
        self.url = f"/control/event/{self.orga.slug}/{self.event.slug}/settings/"

    def form(self):
        doc = self.get_doc(self.url)
        return doc, extract_form_fields(doc.select(".container-fluid form")[0])

    def save(self, data):
        doc = self.post_doc(self.url, data)
        assert doc.select(".alert-success"), doc.select(".alert-danger, .has-error")
        self.event.settings.flush()

    def test_event_inherits_the_background_until_unlocked(self):
        self.orga.settings.set("shop_background_style", "blurred")
        doc, data = self.form()
        box = doc.select_one('[name="settings-shop_background_style"]').find_parent(class_="propagated-settings-box")
        assert box is not None and box.select_one('[name="settings-shop_background_image"]') is not None
        self.save(data)
        assert "shop_background_style" not in self.event.settings._cache()
        self.orga.settings.set("shop_background_style", "darkened")
        assert self.event.settings.shop_background_style == "darkened"

    def test_unlocked_event_keeps_its_own_style(self):
        doc, data = self.form()
        data["decouple"] = "shop_background_image,shop_background_style"
        data["settings-shop_background_style"] = "blurred"
        self.save(data)
        assert self.event.settings._cache()["shop_background_style"] == "blurred"
        self.orga.settings.set("shop_background_style", "darkened")
        assert self.event.settings.shop_background_style == "blurred"

    def test_clearing_the_event_image_restores_the_organizers(self):
        organizer_image = store_image("pub/ccc/sand.png")
        self.orga.settings.set("shop_background_image", organizer_image)
        doc, data = self.form()
        data["decouple"] = "shop_background_image,shop_background_style"
        data["settings-shop_background_image"] = SimpleUploadedFile("stage.png", png("blue"), "image/png")
        self.save(data)
        assert "stage" in self.event.settings._cache()["shop_background_image"]
        doc, data = self.form()
        data["settings-shop_background_image-clear"] = "on"
        self.save(data)
        assert "shop_background_image" not in self.event.settings._cache()
        assert self.event.settings.get("shop_background_image", as_type=str) == organizer_image

    def test_organizer_sets_the_background(self):
        url = f"/control/organizer/{self.orga.slug}/edit"
        self.user.teams.update(all_organizer_permissions=True)
        doc = self.get_doc(url)
        assert doc.select_one('[name="settings-shop_background_image"]') is not None
        choices = [o["value"] for o in doc.select('[name="settings-shop_background_style"] option')] or \
            [i["value"] for i in doc.select('[name="settings-shop_background_style"]')]
        assert choices == ["darkened", "blurred"]
