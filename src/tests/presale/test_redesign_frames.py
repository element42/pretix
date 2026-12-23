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
The shop has two frames while it is being redesigned: the new Tailwind frame
(``pretixpresale/base.html``, ``data-frame="shop"``) and pretix's Bootstrap
frame, kept as ``pretixpresale/legacy/``. Every shop template is listed in
exactly one of ``REDESIGNED`` and ``LEGACY``; a page task moves its templates
from the second list to the first.
"""
import datetime
import re
from decimal import Decimal
from pathlib import Path

from bs4 import BeautifulSoup
from django.test import TestCase
from django.utils.timezone import now
from django_scopes import scopes_disabled
from tests.presale.test_event import EventTestMixin

import pretix
from pretix.base.models import (
    Event, Item, ItemVariation, Order, OrderPosition, Organizer, Quota,
)
from pretix.base.settings import GlobalSettingsObject
from pretix.presale.signals import global_footer_link

NEW_FRAMES = {
    "pretixpresale/base.html",
    "pretixpresale/event/base.html",
    "pretixpresale/organizers/base.html",
}
LEGACY_FRAMES = {
    "pretixpresale/legacy/base.html",
    "pretixpresale/legacy/event_base.html",
    "pretixpresale/legacy/organizer_base.html",
}

REDESIGNED = {
    "pretixpresale/event/index.html",
    "pretixpresale/event/cart.html",
    "pretixpresale/event/resend_link.html",
    "pretixpresale/event/checkout_base.html",
    "pretixpresale/event/checkout_confirm.html",
    "pretixpresale/event/checkout_payment.html",
    "pretixpresale/event/checkout_questions.html",
    "pretixpresale/event/order.html",
    "pretixpresale/event/order_base.html",
    "pretixpresale/event/order_cancel.html",
    "pretixpresale/event/order_modify.html",
    "pretixpresale/event/order_pay.html",
    "pretixpresale/event/order_pay_change.html",
    "pretixpresale/event/order_pay_confirm.html",
    "pretixpresale/event/position.html",
    "pretixpresale/event/position_modify.html",
    "pretixpresale/event/voucher.html",
    "pretixpresale/event/voucher_form.html",
    "pretixpresale/event/waitinglist.html",
    "pretixpresale/event/waitinglist_remove.html",
    "pretixpresale/event/cookies.html",
    "pretixpresale/event/offline.html",
    "pretixpresale/waiting.html",
    "pretixpresale/organizers/index.html",
    "pretixpresale/organizers/accessibility.html",
    # The resale plugin's pages
    "pretixplugins/resale/offer.html",
    "pretixplugins/resale/page.html",
    "pretixplugins/resale/stop.html",
}

LEGACY = {
    # Payment providers' own pages
    "pretixplugins/paypal2/pay.html",
    "pretixplugins/stripe/sca.html",
    "pretixplugins/stripe/sca_return.html",
    # Event pages
    "pretixpresale/event/checkout_addons.html",
    "pretixpresale/event/checkout_customer.html",
    "pretixpresale/event/checkout_membership.html",
    "pretixpresale/event/order_change.html",
    "pretixpresale/event/order_change_confirm.html",
    "pretixpresale/event/order_giftcard.html",
    "pretixpresale/event/position_change.html",
    "pretixpresale/event/position_change_confirm.html",
    "pretixpresale/event/position_giftcard.html",
    "pretixpresale/event/timemachine.html",
    "pretixpresale/legacy/checkout_base.html",
    "pretixpresale/legacy/event_index.html",
    # Organiser pages
    "pretixpresale/organizers/calendar.html",
    "pretixpresale/organizers/calendar_day.html",
    "pretixpresale/organizers/calendar_week.html",
    "pretixpresale/organizers/customer_address_delete.html",
    "pretixpresale/organizers/customer_addresses.html",
    "pretixpresale/organizers/customer_base.html",
    "pretixpresale/organizers/customer_giftcards.html",
    "pretixpresale/organizers/customer_info.html",
    "pretixpresale/organizers/customer_login.html",
    "pretixpresale/organizers/customer_membership.html",
    "pretixpresale/organizers/customer_memberships.html",
    "pretixpresale/organizers/customer_orders.html",
    "pretixpresale/organizers/customer_password.html",
    "pretixpresale/organizers/customer_profile_delete.html",
    "pretixpresale/organizers/customer_profiles.html",
    "pretixpresale/organizers/customer_registration.html",
    "pretixpresale/organizers/customer_resetpw.html",
    "pretixpresale/organizers/customer_setpassword.html",
}

EXTENDS = re.compile(r"""{%\s*extends\s+["']([^"']+)["']""")


def _extends_map():
    """Every template in the installed pretix package that extends another, by template name."""
    extends = {}
    for path in Path(pretix.__file__).parent.rglob("templates/**/*.html"):
        parts = path.parts
        at = len(parts) - 1 - parts[::-1].index("templates")
        match = EXTENDS.search(path.read_text())
        if match:
            extends["/".join(parts[at + 1:])] = match.group(1)
    return extends


def _root(name, extends):
    seen = set()
    while name in extends and name not in seen:
        seen.add(name)
        name = extends[name]
    return name


def test_every_shop_template_names_its_frame():
    extends = _extends_map()
    frames = NEW_FRAMES | LEGACY_FRAMES
    roots = {n: _root(n, extends) for n in extends if n not in frames}
    shop = {n for n, r in roots.items() if r in ("pretixpresale/base.html", "pretixpresale/legacy/base.html")}

    assert not REDESIGNED & LEGACY
    assert shop == REDESIGNED | LEGACY, (
        f"not listed: {sorted(shop - REDESIGNED - LEGACY)}, gone: {sorted((REDESIGNED | LEGACY) - shop)}"
    )
    assert {n for n in REDESIGNED if roots[n] != "pretixpresale/base.html"} == set()
    assert {n for n in LEGACY if roots[n] != "pretixpresale/legacy/base.html"} == set()


FLAGS = "pretixpresale/shop/vendor/flag-icons/4x3/"


INCLUDE = re.compile(r"""{%\s*include\s+["']([^"']+)["']""")
CLASS_ATTR = re.compile(r"""class="([^"]*)\"""")


def test_new_frame_templates_use_only_icons_font_awesome_7_has():
    # The new frame loads Font Awesome 7 only. A name it lacks, such as
    # pretix's "fa-clock-o" (Font Awesome 4), draws an empty, fixed-width box.
    from django.contrib.staticfiles import finders

    with open(finders.find("pretixpresale/shop/vendor/fontawesome/css/fontawesome.min.css")) as f:
        defined = set(re.findall(r"\.(fa-[a-z0-9-]+)", f.read()))
    templates = {}
    for path in Path(pretix.__file__).parent.rglob("templates/**/*.html"):
        parts = path.parts
        at = len(parts) - 1 - parts[::-1].index("templates")
        templates["/".join(parts[at + 1:])] = path.read_text()
    todo, seen = list(NEW_FRAMES | REDESIGNED), set()
    while todo:
        name = todo.pop()
        if name in seen or name not in templates:
            continue
        seen.add(name)
        todo += INCLUDE.findall(templates[name])
    missing = sorted(
        (name, token) for name in seen
        for attr in CLASS_ATTR.findall(templates[name])
        for token in attr.split()
        if token.startswith("fa-") and "{" not in token and token not in defined
    )
    assert missing == [], missing


def test_language_flag_names_a_flag_for_every_language_pretix_offers():
    from django.conf import settings
    from django.contrib.staticfiles import finders

    from pretix.base.templatetags.locale import language_flag

    for code, _name in settings.ALL_LANGUAGES:
        path = language_flag(code)
        assert path.startswith(FLAGS) and path.endswith(".svg"), code
        assert finders.find(path) is not None, path


def test_language_flag_takes_a_region_where_a_language_has_no_country():
    from pretix.base.templatetags.locale import language_flag

    assert language_flag("en") == FLAGS + "gb.svg"
    assert language_flag("nl-informal") == FLAGS + "nl.svg"
    assert language_flag("de-informal") == FLAGS + "de.svg"
    # Catalonia, Galicia, the Basque Country, the Arab League and Mexico.
    assert language_flag("ca") == FLAGS + "es-ct.svg"
    assert language_flag("gl") == FLAGS + "es-ga.svg"
    assert language_flag("eu") == FLAGS + "es-pv.svg"
    assert language_flag("ar") == FLAGS + "arab.svg"
    assert language_flag("es-419") == FLAGS + "mx.svg"
    assert language_flag("") == ""
    assert language_flag("xx") == ""


def test_page_is_as_tall_as_the_visible_screen():
    # On a phone, 100vh is the screen without the browser's bars: a page that
    # tall puts the footer below the fold. 100dvh is what is visible.
    import re

    from django.contrib.staticfiles import finders

    with open(finders.find("pretixpresale/shop/shop.build.css")) as f:
        css = f.read()
    for selector in ("body.shop-page", ".shop-column"):
        rules = re.findall(re.escape(selector) + r"\{([^}]*)\}", css)
        assert any("min-height:100dvh" in r for r in rules), selector
    assert "100vh" not in css


class ShopFrameTest(EventTestMixin, TestCase):
    def resend_url(self):
        return f"/{self.orga.slug}/{self.event.slug}/resend/"

    def test_redesigned_page_has_new_frame_without_bootstrap(self):
        r = self.client.get(self.resend_url())
        assert r.status_code == 200
        html = r.content.decode()
        assert 'data-frame="shop"' in html
        assert "pretixpresale/shop/shop.build.css" in html
        assert "jquery" not in html.lower()
        assert "bootstrap" not in html.lower()

    def test_error_message_shows_in_new_frame(self):
        # An address that is not one re-renders the page with pretix's error.
        r = self.client.post(self.resend_url(), {"email": "not-an-email"}, follow=True)
        doc = BeautifulSoup(r.content, "lxml")
        alert = doc.select_one('[data-frame="shop"] .alert-danger[role="alert"]')
        assert alert is not None
        assert alert.get("id") == "error-message"
        assert "difficulties processing your input" in alert.text
        # The field keeps the class hooks pretix's tests and plugins select on.
        field = doc.select_one('[data-frame="shop"] .form-group.has-error')
        assert field is not None
        assert field.select_one('.help-block') is not None
        assert field.select_one('input[name="email"]') is not None

    def test_footer_has_credit_and_language_menu(self):
        self.event.settings.locales = ["en", "nl"]
        r = self.client.get(self.resend_url())
        doc = BeautifulSoup(r.content, "lxml")
        footer = doc.select_one('[data-frame="shop"] footer')
        assert footer.select_one('a[href*="pretix.eu"]') is not None
        menu = footer.select_one("details.language-menu")
        hrefs = [a["href"] for a in menu.select("a")]
        assert f"/locale/set?locale=nl&next={self.resend_url()}" in hrefs

    def test_footer_first_row_is_the_links_then_the_language_button(self):
        self.event.settings.locales = ["en", "nl"]
        doc = BeautifulSoup(self.client.get(self.resend_url()).content, "lxml")
        row = doc.select_one('[data-frame="shop"] footer .shop-footer-row')
        assert row is not None
        assert row.select_one(":scope > nav.shop-footer-links") is not None
        children = row.find_all(recursive=False)
        assert children[-1].name == "details" and "language-menu" in children[-1]["class"]
        assert row.select_one('a[href*="pretix.eu"]') is None
        assert row.select_one("a.shop-source") is None

    def test_footer_second_row_is_the_credit_then_the_source(self):
        self.event.settings.locales = ["en", "nl"]
        doc = BeautifulSoup(self.client.get(self.resend_url()).content, "lxml")
        first = doc.select_one('[data-frame="shop"] footer .shop-footer-row')
        credit = first.find_next_sibling()
        assert "shop-footer-credit" in credit["class"]
        assert credit.select_one('a[href*="pretix.eu"]').text.strip() == "powered by pretix"
        assert credit.find_all(recursive=False)[-1] is credit.select_one(":scope > a.shop-source")

    def test_language_button_is_the_current_languages_flag_and_an_arrow(self):
        self.event.settings.locales = ["en", "nl"]
        self.client.cookies["pretix_language"] = "nl"
        doc = BeautifulSoup(self.client.get(self.resend_url()).content, "lxml")
        summary = doc.select_one("footer details.language-menu summary")
        flag = summary.select_one("img")
        assert flag["src"].endswith(FLAGS + "nl.svg")
        assert flag["alt"] == ""
        assert summary.select_one("i.fa-globe") is None
        assert summary.select_one('i.fa-solid.fa-chevron-down[aria-hidden="true"]') is not None
        # Its name is the hidden text: no language's name shows on the button.
        assert summary.get("aria-label") is None
        assert summary.select_one(".sr-only").text.strip() == "taal kiezen"
        assert summary.get_text(" ", strip=True) == "taal kiezen"

    def test_footer_credit_reads_powered_by_pretix_in_every_language(self):
        self.event.settings.locales = ["en", "nl", "de"]
        for language in ["en", "nl", "de"]:
            self.client.cookies["pretix_language"] = language
            doc = BeautifulSoup(self.client.get(self.resend_url()).content, "lxml")
            credit = doc.select_one('[data-frame="shop"] footer a[href*="pretix.eu"]')
            assert credit.text.strip() == "powered by pretix", language

    def _credit_links(self, licence):
        # The credit's links, under the licence settings the admin entered.
        GlobalSettingsObject().settings.license_check_input = licence
        doc = BeautifulSoup(self.client.get(self.resend_url()).content, "lxml")
        credit = doc.select_one('[data-frame="shop"] footer .shop-footer-credit')
        return [
            (a.get_text(" ", strip=True), a["href"]) for a in credit.select("a")
            if any(part in a["href"] for part in ("pretix.eu", "example.org", "agpl_source"))
        ]

    def test_footer_credit_names_a_white_label_and_links_it(self):
        links = self._credit_links({"poweredby_name": "Example Shop", "poweredby_url": "https://example.org/"})
        assert [text for text, _ in links] == ["powered by Example Shop", "based on pretix"]
        assert "example.org" in links[0][1]
        assert "pretix.eu" in links[1][1]

    def test_footer_credit_names_a_white_label_without_a_link(self):
        links = self._credit_links({"poweredby_name": "Example Shop"})
        assert links == [(links[0][0], links[0][1])]
        assert links[0][0] == "powered by Example Shop based on pretix"
        assert "pretix.eu" in links[0][1]

    def test_footer_links_the_source_code_under_the_agpl(self):
        links = self._credit_links({"base_license": "agpl"})
        assert [text for text, _ in links] == ["powered by pretix", "source code"]
        assert links[1][1].endswith("/agpl_source")

    def test_language_list_shows_a_flag_and_each_languages_own_name(self):
        self.event.settings.locales = ["en", "nl"]
        doc = BeautifulSoup(self.client.get(self.resend_url()).content, "lxml")
        links = {a["lang"]: a for a in doc.select("footer details.language-menu li a")}
        assert links["nl"].text.strip() == "Nederlands"
        assert links["nl"].select_one("img")["src"].endswith(FLAGS + "nl.svg")
        assert links["nl"].select_one("img")["alt"] == ""
        assert links["en"].text.strip() == "English"
        assert links["en"].select_one("img")["src"].endswith(FLAGS + "gb.svg")
        assert links["en"].get("aria-current") == "true"
        assert links["nl"].get("aria-current") is None

    def test_frame_loads_its_icons_and_scripts_as_files(self):
        doc = BeautifulSoup(self.client.get(self.resend_url()).content, "lxml")
        styles = [link["href"] for link in doc.select('link[rel="stylesheet"]')]
        assert any("pretixpresale/shop/vendor/fontawesome/css/fontawesome.min.css" in h for h in styles)
        assert any("pretixpresale/shop/vendor/fontawesome/css/solid.min.css" in h for h in styles)
        modules = [sc["src"] for sc in doc.select('script[type="module"][src]')]
        assert any("pretixpresale/shop/js/forms.js" in m for m in modules)
        assert any("pretixpresale/shop/js/menus.js" in m for m in modules)
        # First: the scripts that send a form find it there.
        assert "pretixpresale/shop/js/task.js" in modules[0]
        assert doc.body["data-message-sending"] and doc.body["data-message-offline"]
        # No script runs inline: pretix's Content-Security-Policy forbids it.
        assert [sc for sc in doc.select("script:not([src])") if sc.get("type") != "text/plain"] == []

    def test_frame_names_its_files_by_their_contents(self):
        # The files keep their names from release to release; a version from
        # their contents makes a browser fetch a changed file again.
        import hashlib

        from django.contrib.staticfiles import finders

        doc = BeautifulSoup(self.client.get(self.resend_url()).content, "lxml")
        urls = [link["href"] for link in doc.select('link[rel="stylesheet"]')]
        urls += [sc["src"] for sc in doc.select('script[type="module"][src]')]
        for path in (
            "pretixpresale/shop/vendor/fontawesome/css/fontawesome.min.css",
            "pretixpresale/shop/vendor/fontawesome/css/solid.min.css",
            "pretixpresale/shop/shop.build.css",
            "pretixpresale/shop/js/forms.js",
            "pretixpresale/shop/js/menus.js",
        ):
            with open(finders.find(path), "rb") as f:
                version = hashlib.sha256(f.read()).hexdigest()[:16]
            assert [u for u in urls if path in u] == [f"/static/{path}?v={version}"], path

    def test_frame_gives_the_form_script_its_words_in_the_shops_language(self):
        self.event.settings.locales = ["nl"]
        self.event.settings.locale = "nl"
        doc = BeautifulSoup(self.client.get(self.resend_url()).content, "lxml")
        body = doc.select_one("body.shop-page")
        assert body["data-message-required"] == "Dit veld is verplicht."
        assert body["data-message-email"] == "Voer een geldig e-mailadres in."
        assert body["data-message-invalid"] == "Voer een geldige waarde in."

    def test_footer_has_no_language_menu_for_one_language(self):
        self.event.settings.locales = ["en"]
        doc = BeautifulSoup(self.client.get(self.resend_url()).content, "lxml")
        assert doc.select_one("footer details.language-menu") is None

    def test_footer_has_the_organisers_links(self):
        self.event.settings.contact_mail = "orga@example.org"
        self.event.settings.privacy_url = "https://example.org/privacy"
        self.event.settings.imprint_url = "https://example.org/imprint"
        doc = BeautifulSoup(self.client.get(self.resend_url()).content, "lxml")
        footer = doc.select_one('[data-frame="shop"] footer')
        labels = {a.text.strip() for a in footer.select("a")}
        assert {"Contact", "Privacy policy", "Imprint"} <= labels

    def test_footer_keeps_a_plugin_links_css_class(self):
        def link(sender, request, **kwargs):
            return {"url": "https://example.org/x", "label": "X", "cssclass": "x-link"}

        global_footer_link.connect(link, dispatch_uid="test_footer_css_class")
        try:
            doc = BeautifulSoup(self.client.get(self.resend_url()).content, "lxml")
        finally:
            global_footer_link.disconnect(dispatch_uid="test_footer_css_class")
        assert doc.select_one('[data-frame="shop"] footer a.x-link') is not None

    def test_event_links_back_to_the_organiser_when_set(self):
        self.event.settings.organizer_link_back = True
        for url in (self.resend_url(), f"/{self.orga.slug}/{self.event.slug}/"):
            doc = BeautifulSoup(self.client.get(url).content, "lxml")
            back = doc.select_one('[data-frame="shop"] a.shop-back')
            assert back is not None, url
            assert back["href"].endswith(f"/{self.orga.slug}/")
            assert back.get_text(strip=True) == "All events"
            assert back.select_one("i.fa-chevron-left")["aria-hidden"] == "true"

    def test_time_machine_link_has_the_frames_clock_icon(self):
        # The frame loads Font Awesome 7, which has no "fa-clock-o": that
        # name left an empty, fixed-width icon before the link's text.
        self.event.testmode = True
        self.event.save()
        self.client.login(email="dummy@dummy.dummy", password="dummy")
        doc = BeautifulSoup(self.client.get(f"/{self.orga.slug}/{self.event.slug}/").content, "lxml")
        link = doc.select_one('[data-frame="shop"] .alert-testmode a[href*="timemachine"]')
        assert link is not None
        assert link.select_one('i.fa-solid.fa-clock[aria-hidden="true"]') is not None
        assert link.get_text(" ", strip=True) == "time machine"
        assert "fa-clock-o" not in str(doc)

    def test_footer_links_the_forks_source_after_the_credit(self):
        self.event.settings.locales = ["en", "nl"]
        doc = BeautifulSoup(self.client.get(self.resend_url()).content, "lxml")
        row = doc.select_one('[data-frame="shop"] footer .shop-footer-credit')
        source = row.select_one(":scope > a.shop-source")
        assert source["href"] == "https://github.com/element42/pretix"
        assert source["rel"] == ["noopener"]
        assert source.select_one('svg[aria-hidden="true"]') is not None
        assert source.get_text(" ", strip=True) == "Source code on GitHub"
        assert source.find_previous_sibling().select_one('a[href*="pretix.eu"]') is not None

    def test_footer_links_the_forks_source_with_one_language(self):
        self.event.settings.locales = ["en"]
        doc = BeautifulSoup(self.client.get(self.resend_url()).content, "lxml")
        assert doc.select_one('[data-frame="shop"] footer .shop-footer-credit > a.shop-source') is not None

    def test_footer_names_the_source_link_in_the_shops_language(self):
        self.event.settings.locales = ["nl", "de"]
        for language, name in [("nl", "Broncode op GitHub"), ("de", "Quellcode auf GitHub")]:
            self.client.cookies["pretix_language"] = language
            doc = BeautifulSoup(self.client.get(self.resend_url()).content, "lxml")
            assert doc.select_one("footer a.shop-source").get_text(" ", strip=True) == name, language


class LegacyFrameTest(TestCase):
    @scopes_disabled()
    def _order(self):
        orga = Organizer.objects.create(name="CCC", slug="ccc")
        event = Event.objects.create(
            organizer=orga, name="30C3", slug="30c3",
            date_from=datetime.datetime(now().year + 1, 12, 26, tzinfo=datetime.timezone.utc),
            presale_end=now() + datetime.timedelta(days=5),
            live=True,
        )
        event.settings.change_allow_user_variation = True
        event.settings.change_allow_user_price = "any"
        shirt = Item.objects.create(event=event, name="T-Shirt", default_price=12)
        red = ItemVariation.objects.create(item=shirt, default_price=14, value="Red")
        blue = ItemVariation.objects.create(item=shirt, value="Blue")
        quota = Quota.objects.create(event=event, name="Shirts", size=2)
        quota.items.add(shirt)
        quota.variations.add(red, blue)
        order = Order.objects.create(
            status=Order.STATUS_PENDING, event=event, email="admin@localhost",
            datetime=now(), expires=now() + datetime.timedelta(days=10), total=Decimal("14"),
            sales_channel=orga.sales_channels.get(identifier="web"), locale="en",
        )
        OrderPosition.objects.create(order=order, item=shirt, variation=red, price=Decimal("14"))
        return order

    def test_legacy_page_keeps_bootstrap(self):
        order = self._order()
        r = self.client.get(f"/ccc/30c3/order/{order.code}/{order.secret}/change")
        assert r.status_code == 200
        assert 'data-frame="legacy"' in r.content.decode()
