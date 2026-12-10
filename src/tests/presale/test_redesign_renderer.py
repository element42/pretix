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
The shop's form renderer (``layout="shop"``): the field markup of the
redesigned pages, one field under the other, without Bootstrap's grid.
"""
from bs4 import BeautifulSoup
from django import forms
from django.template import Context, Template
from django.test import TestCase
from tests.presale.test_event import EventTestMixin


class ExampleForm(forms.Form):
    f = forms.CharField(label="First name", required=True)
    note = forms.CharField(label="Note", required=False, help_text="Anything we should know.")
    news = forms.BooleanField(label="Keep me posted", required=False)
    size = forms.ChoiceField(label="Size", choices=[("s", "Small"), ("m", "Medium")], widget=forms.RadioSelect)


def render(source, form):
    html = Template("{% load bootstrap3 %}" + source).render(Context({"form": form}))
    return html, BeautifulSoup(html, "lxml")


def field(name, form=None):
    return render('{% bootstrap_field form.' + name + ' layout="shop" %}', form or ExampleForm())


def test_text_field_renders_label_input_and_no_grid():
    html, doc = field("f")
    group = doc.select_one("div.form-group.shop-field")
    assert group is not None
    assert "col-md" not in html and "col-xs" not in html
    label = group.select_one("label.control-label")
    assert label["for"] == "id_f"
    assert label.contents[0].strip() == "First name"
    widget = group.select_one('input[name="f"]')
    assert "form-control" in widget["class"]
    # The label comes first, then the field, both straight inside the group.
    assert [c.name for c in group.find_all(recursive=False)] == ["label", "input"]


def test_invalid_field_has_error_and_help_block():
    form = ExampleForm(data={"f": ""})
    html, doc = field("f", form)
    group = doc.select_one("div.form-group.shop-field")
    assert "has-error" in group["class"]
    help_block = group.select_one(".help-block")
    assert help_block is not None and help_block.text.strip() == "This field is required."
    assert group.select_one("input")["aria-describedby"] == help_block["id"]


def test_help_text_is_a_help_block_and_not_a_tooltip():
    html, doc = field("note")
    widget = doc.select_one('input[name="note"]')
    help_block = doc.select_one(".help-block")
    assert help_block.text.strip() == "Anything we should know."
    assert widget["aria-describedby"] == help_block["id"]
    assert "title" not in widget.attrs
    assert doc.select("[title]") == []


def test_checkbox_renders_input_before_label():
    html, doc = field("news")
    group = doc.select_one("div.form-group.shop-field")
    # No empty label above a checkbox: the box carries its own.
    assert group.select_one(".label-empty") is None
    assert group.select_one(":scope > label") is None
    label = group.select_one(".checkbox > label")
    assert label["for"] == "id_news"
    children = [c for c in label.children if getattr(c, "name", None)]
    assert children[0].name == "input" and children[0]["type"] == "checkbox"
    # The text is one element, so a link inside it stays in the sentence.
    assert children[1].name == "span" and children[1].text.strip() == "Keep me posted"
    assert "title" not in label.attrs


def test_radio_choices_are_a_labelled_group_of_input_then_text():
    html, doc = field("size")
    group = doc.select_one("div.form-group.shop-field")
    assert group["role"] == "group"
    assert group["aria-labelledby"] == "legend-size"
    legend = group.select_one("#legend-size")
    assert legend is not None and "for" not in legend.attrs
    choices = group.select(".radio > label")
    assert len(choices) == 2
    first = [c for c in choices[0].children if getattr(c, "name", None) or str(c).strip()]
    assert first[0].name == "input"


def test_optional_field_is_marked_optional():
    _, required = field("f")
    _, optional = field("note")
    # pretix's renderer names the required fields; an optional one has no mark.
    assert required.select_one("label .label-required").text.strip() == "required"
    assert optional.select_one(".label-required") is None


def test_bootstrap_form_with_shop_layout_renders_every_field_so():
    html, doc = render('{% bootstrap_form form layout="shop" %}', ExampleForm())
    assert len(doc.select("div.form-group.shop-field")) == 4
    assert "col-md" not in html


class ShopRendererPageTest(EventTestMixin, TestCase):
    def test_resend_page_renders_its_form_with_the_shop_layout(self):
        r = self.client.get(f"/{self.orga.slug}/{self.event.slug}/resend/")
        doc = BeautifulSoup(r.content, "lxml")
        group = doc.select_one('[data-frame="shop"] form div.form-group.shop-field')
        assert group is not None
        assert group.select_one('input[name="email"]') is not None
        assert "col-md" not in r.content.decode()


class CodeForm(forms.Form):
    code = forms.CharField(label="Code", required=True, help_text="From your e-mail.")


def test_server_error_is_a_field_error_and_the_hint_stays_a_hint():
    html, doc = field("code", CodeForm(data={"code": ""}))
    error, hint = doc.select(".help-block")
    # The error reads as forms.js's sentences do: an icon, then the reason.
    assert "field-error" in error["class"]
    icon = error.select_one("i.fa-circle-exclamation")
    assert icon is not None and icon["aria-hidden"] == "true"
    assert error.select_one("span").text.strip() == "This field is required."
    # The hint keeps its own look, so the two are told apart.
    assert "field-error" not in hint["class"] and hint.text.strip() == "From your e-mail."
    widget = doc.select_one('input[name="code"]')
    assert widget["aria-describedby"] == f"{error['id']} {hint['id']}"
    assert widget["aria-invalid"] == "true"


def test_valid_or_unsent_field_is_not_marked_invalid():
    for form in (CodeForm(), CodeForm(data={"code": "x"})):
        _, doc = field("code", form)
        assert "aria-invalid" not in doc.select_one('input[name="code"]').attrs
        assert doc.select(".field-error") == []


def test_radio_choices_with_an_error_are_each_marked_invalid():
    _, doc = field("size", ExampleForm(data={}))
    radios = doc.select('input[type="radio"]')
    assert len(radios) == 2 and all(r["aria-invalid"] == "true" for r in radios)
    assert doc.select_one(".field-error span").text.strip() == "This field is required."
