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
The checkout's pages in the shop's look: "Your details" (the contact form,
name parts side by side) and the pay page (a tile per payment method, the
basket folded, the confirm texts as checkboxes and one button that pays and
places the order). The confirmation step stays for providers that send the
buyer elsewhere first. Every page works as plain HTML forms, without scripts.
"""
from datetime import timedelta
from decimal import Decimal
from unittest import mock
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from django import forms
from django.test import TestCase
from django.utils.timezone import now
from django_scopes import scopes_disabled
from i18nfield.strings import LazyI18nString

from pretix.base.models import CartPosition, Order
from pretix.base.settings import LazyI18nStringList
from pretix.base.templatetags.money import money_filter

from .test_checkout import BaseCheckoutTestCase


def html(response):
    assert response.status_code == 200, response.status_code
    return BeautifulSoup(response.content.decode(), 'lxml')


def form_data(form, submitter=None):
    """What a browser without scripts sends for ``form``: its enabled fields,
    the checked boxes and choices, and the button pressed."""
    data = {}
    for field in form.select('input, select, textarea'):
        name = field.get('name')
        if not name or field.has_attr('disabled'):
            continue
        if field.name == 'select':
            option = field.select_one('option[selected]') or field.select_one('option')
            value = option.get('value', option.text) if option else ''
        elif field.name == 'textarea':
            # A browser drops the newline that follows <textarea>.
            value = field.text[1:] if field.text.startswith('\n') else field.text
        else:
            kind = field.get('type', 'text')
            if kind in ('submit', 'button', 'image', 'reset', 'file'):
                continue
            if kind in ('checkbox', 'radio') and not field.has_attr('checked'):
                continue
            value = field.get('value', 'on' if kind in ('checkbox', 'radio') else '')
        data.setdefault(name, []).append(value)
    if submitter is not None and submitter.get('name'):
        data.setdefault(submitter['name'], []).append(submitter.get('value', ''))
    return data


class CheckoutPagesTest(BaseCheckoutTestCase, TestCase):
    def setUp(self):
        super().setUp()
        self.event.settings.confirm_texts = LazyI18nStringList([LazyI18nString({'en': 'I agree'})])
        self.base = '/%s/%s/' % (self.orga.slug, self.event.slug)
        self.questions_url = self.base + 'checkout/questions/'
        self.pay_url = self.base + 'checkout/payment/'
        self.confirm_url = self.base + 'checkout/confirm/'

    def fill_cart(self):
        with scopes_disabled():
            return CartPosition.objects.create(
                event=self.event, cart_id=self.session_key, item=self.ticket,
                price=23, expires=now() + timedelta(minutes=10)
            )

    def orders(self):
        with scopes_disabled():
            return list(Order.objects.all())

    def money(self, value):
        return money_filter(Decimal(value), self.event.currency)

    def pay_form(self, doc):
        return doc.select_one('main form:has(input[name="place_order"])')

    def option(self, doc, identifier):
        radio = doc.select_one('input[type="radio"][name="payment"][value="%s"]' % identifier)
        return radio.find_parent(class_='pay-option')

    # Your details

    def test_details_page_name_parts_side_by_side_and_email_twice(self):
        self.event.settings.set('invoice_address_asked', False)
        self.event.settings.set('invoice_name_required', True)
        self.event.settings.set('name_scheme', 'given_family')
        self.event.settings.set('order_email_asked_twice', True)
        self.fill_cart()
        doc = html(self.client.get(self.questions_url))
        assert doc.select_one('main .page-title h1').text.strip() == 'Your details'
        form = doc.select_one('main form.page-form')
        pair = form.select_one('.field-pair')
        groups = pair.find_all(class_='form-group', recursive=False)
        assert len(groups) == 2
        for group, (suffix, label) in zip(groups, [('name_parts_0', 'Given name'), ('name_parts_1', 'Family name')]):
            field = group.select_one('input')
            assert field['name'].endswith(suffix)
            assert group.select_one('label[for="%s"]' % field['id']).text.strip().startswith(label)
        assert form.select_one('input[name="email"]')['type'] == 'email'
        assert form.select_one('input[name="email_repeat"]')['type'] == 'email'
        assert len(form.select('button.btn-main[type="submit"]')) == 1

    def test_details_page_name_parts_are_grouped_under_the_question_label(self):
        self.event.settings.set('invoice_address_asked', False)
        self.event.settings.set('invoice_name_required', True)
        self.event.settings.set('name_scheme', 'given_family')
        self.fill_cart()
        doc = html(self.client.get(self.questions_url))
        pair = doc.select_one('main form.page-form .field-pair')
        # The parts' own labels say which part; the group says whose name.
        assert pair.name == 'fieldset'
        legend = pair.select_one('legend')
        assert legend.text.strip().startswith('Name')
        # Only for screen readers: on screen the parts' own labels suffice.
        assert 'sr-only' in legend['class']

    def test_details_page_shows_plugin_contact_field(self):
        self.event.settings.set('testdummy_contact_field', True)
        self.fill_cart()
        doc = html(self.client.get(self.questions_url))
        field = doc.select_one('main form.page-form .form-panel input[name="testdummy_membership"]')
        assert field is not None
        assert doc.select_one('label[for="%s"]' % field['id']).text.strip().startswith('Membership number')

    def test_details_page_plugin_fields_that_name_a_panel_share_it(self):
        def field(label, **attrs):
            made = forms.CharField(label=label, required=False)
            for name, value in attrs.items():
                setattr(made, name, value)
            return made

        self.fill_cart()
        panel = {'panel': 'About <you>', 'panel_text': 'Only if you like.'}
        answer = {'plain': field('Plain'), 'age': field('Age', **panel), 'town': field('Town', **panel)}
        with mock.patch('pretix.presale.forms.checkout.contact_form_fields.send', return_value=[(None, answer)]):
            doc = html(self.client.get(self.questions_url))
        panels = {p.select_one('[name=%s]' % name): p for p in doc.select('.form-panel') for name in ('plain', 'age', 'town')
                  if p.select_one('[name=%s]' % name)}
        by_name = {f['name']: p for f, p in panels.items()}
        assert by_name['plain'].select_one('[name=email]')
        assert by_name['age'] is by_name['town']
        assert not by_name['age'].select_one('[name=email]')
        assert by_name['age'].select_one('h2.panel-title').text == 'About <you>'
        assert by_name['age'].select_one('.panel-text').text.strip() == 'Only if you like.'
        assert len(doc.select('[name=age]')) == len(doc.select('[name=town]')) == 1

    def test_details_page_plugin_checkbox_has_its_own_panel(self):
        # A checkbox a plugin adds to the contact form, such as a newsletter
        # opt-in, stands in a panel of its own below the details, as the pay
        # page's confirm texts do; the plugin's other fields stay with the email.
        self.event.settings.set('invoice_address_asked', False)
        self.event.settings.set('invoice_name_required', True)
        self.event.settings.set('testdummy_contact_field', True)
        self.event.settings.set('testdummy_contact_checkbox', True)
        self.fill_cart()
        doc = html(self.client.get(self.questions_url))
        form = doc.select_one('main form.page-form')
        contact = form.select_one('section[aria-labelledby="contact-title"]')
        assert contact.select_one('input[name="testdummy_membership"]') is not None
        assert contact.select_one('input[name="testdummy_news"]') is None
        box = form.select_one('input[type="checkbox"][name="testdummy_news"]')
        panel = box.find_parent(class_='form-panel')
        assert panel.select('input') == [box]
        assert doc.select_one('label[for="%s"]' % box['id']).text.strip() == 'Keep me posted'
        assert panel.find_next_sibling() == form.select_one('button.btn-main')

        data = form_data(form, form.select_one('button.btn-main'))
        data.update(email=['koper@example.com'], testdummy_news=['on'])
        data['name_parts_0'] = ['Sam Koper']
        response = self.client.post(self.questions_url, data)
        assert response.status_code == 302, response.status_code
        doc = html(self.client.get(self.questions_url))
        assert doc.select_one('input[name="testdummy_news"]').has_attr('checked')

    # The pay page

    def test_pay_page_has_one_radio_per_method_with_provider_html(self):
        self.event.settings.set('payment_testdummy__enabled', True)
        self.event.settings.set('testdummy_form', True)
        self.fill_cart()
        doc = html(self.client.get(self.pay_url))
        form = self.pay_form(doc)
        radios = form.select('input[type="radio"][name="payment"]')
        assert sorted(r['value'] for r in radios) == ['banktransfer', 'testdummy']
        for radio in radios:
            assert radio.find_parent('label')['class'] == ['pay-tile']
        # The provider's own fields sit in its tile, and only there.
        assert self.option(doc, 'testdummy').select_one('input[name="payment_testdummy-reference"]') is not None
        assert self.option(doc, 'banktransfer').select_one('input[name="payment_testdummy-reference"]') is None
        assert len(form.select('input[name="payment_testdummy-reference"]')) == 1

    def test_pay_page_shows_fees_and_total_on_button(self):
        self.event.settings.set('payment_banktransfer__fee_abs', '1.00')
        self.event.settings.set('payment_testdummy__enabled', True)
        self.fill_cart()
        doc = html(self.client.get(self.pay_url))
        assert self.option(doc, 'banktransfer').select_one('.pay-tile .fee').text.strip() == '+ ' + self.money('1.00')
        assert self.option(doc, 'testdummy').select_one('.pay-tile .fee') is None
        radio = doc.select_one('input[name="payment"][value="banktransfer"]')
        assert radio['data-pay-label'] == 'Pay ' + self.money('24.00')
        assert doc.select_one('input[name="payment"][value="testdummy"]')['data-pay-label'] == 'Pay ' + self.money('23.00')
        # No method chosen yet: the button pays the basket's total.
        button = self.pay_form(doc).select('button.btn-main')
        assert len(button) == 1 and button[0].text.strip() == 'Pay ' + self.money('23.00')

        # A single method is chosen already, and its fee is on the button.
        self.event.settings.set('payment_testdummy__enabled', False)
        doc = html(self.client.get(self.pay_url))
        assert self.pay_form(doc).select_one('button.btn-main').text.strip() == 'Pay ' + self.money('24.00')

    def test_pay_page_basket_is_folded_and_editable(self):
        self.fill_cart()
        doc = html(self.client.get(self.pay_url))
        fold = doc.select_one('main details.basket-fold')
        assert fold is not None and not fold.has_attr('open')
        assert self.money('23.00') in fold.select_one('summary .sum').text
        line = fold.select_one('.basket .basket-line form')
        assert '/cart/set' in line['action'] and 'next=' + self.pay_url in line['action']
        # The basket's forms stand outside the pay form.
        assert fold.find_parent('form') is None

    def test_pay_page_confirm_texts_are_checkboxes(self):
        self.fill_cart()
        doc = html(self.client.get(self.pay_url))
        form = self.pay_form(doc)
        box = form.select_one('input[type="checkbox"][name="confirm_confirm_text_0"]')
        assert box['value'] == 'yes' and box.has_attr('required')
        assert 'I agree' in box.find_parent('label').text
        assert form.select_one('input[type="hidden"][name="place_order"]')['value'] == '1'
        assert form.select_one('input[type="hidden"][name="shown_total"]')['value'] == '23.00'

    # The confirmation step

    def test_confirm_page_still_places_order_for_redirect_provider(self):
        self.event.settings.set('payment_testdummy__enabled', True)
        self.event.settings.set('testdummy_redirect_prepare', True)
        self.fill_cart()
        response = self.client.post(self.pay_url, {
            'payment': 'testdummy', 'place_order': '1', 'shown_total': '23.00',
            'confirm_confirm_text_0': 'yes',
        })
        assert response.status_code == 302 and response['Location'] == '/x/'
        assert self.orders() == []

        # The provider sends the buyer back to the confirmation step.
        doc = html(self.client.get(self.confirm_url))
        assert doc.select_one('main .page-title h1') is not None
        form = doc.select_one('main form:has(input[name="confirm_confirm_text_0"])')
        box = form.select_one('input[name="confirm_confirm_text_0"]')
        assert box.has_attr('required')
        box['checked'] = 'checked'
        button = form.select_one('button.btn-main[type="submit"]')
        response = self.client.post(self.confirm_url, form_data(form, button))
        orders = self.orders()
        assert len(orders) == 1
        with scopes_disabled():
            assert orders[0].payments.get().provider == 'testdummy'
        assert response.status_code == 302
        assert '/order/%s/%s/' % (orders[0].code, orders[0].secret) in response['Location']

    def test_checkout_without_scripts_from_event_page_to_order(self):
        # The event page: one ticket, sent with the page's own form.
        doc = html(self.client.get(self.base))
        field = doc.select_one('.ticket input[type="number"]')
        field['value'] = '1'
        form = field.find_parent('form')
        response = self.client.post(form['action'], form_data(form, form.select_one('button[type="submit"]')))
        assert response.status_code == 302
        response = self.client.get(self.base + 'checkout/start', follow=True)
        assert urlparse(response.redirect_chain[-1][0]).path == self.questions_url

        # Your details: the email comes from the cart's session.
        form = html(response).select_one('main form.page-form')
        assert form.select_one('input[name="email"]')['value'] == 'admin@localhost'
        response = self.client.post(self.questions_url, form_data(form, form.select_one('button.btn-main')))
        assert response.status_code == 302 and response['Location'].endswith(self.pay_url)

        # The pay page: the only method is chosen; agree and pay.
        form = self.pay_form(html(self.client.get(self.pay_url)))
        assert form.select_one('input[name="payment"][value="banktransfer"]').has_attr('checked')
        form.select_one('input[name="confirm_confirm_text_0"]')['checked'] = 'checked'
        response = self.client.post(self.pay_url, form_data(form, form.select_one('button.btn-main')))
        orders = self.orders()
        assert len(orders) == 1
        assert response.status_code == 302
        assert '/order/%s/%s/' % (orders[0].code, orders[0].secret) in response['Location']
        with scopes_disabled():
            assert orders[0].payments.get().provider == 'banktransfer'
            assert orders[0].total == 23
            assert orders[0].email == 'admin@localhost'
