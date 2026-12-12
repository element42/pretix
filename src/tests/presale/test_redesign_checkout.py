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
The payment step can place the order: a post with ``place_order=1`` carries
the chosen method, the confirm texts' checkboxes and the total the buyer saw.
Without ``place_order`` pretix's two steps work as before, and a provider that
redirects still returns to the confirmation step.
"""
from datetime import timedelta
from unittest import mock

from bs4 import BeautifulSoup
from django.test import TestCase, override_settings
from django.utils.timezone import now
from django_scopes import scopes_disabled
from i18nfield.strings import LazyI18nString

from pretix.base.models import CartPosition, Order
from pretix.base.settings import LazyI18nStringList

from .test_checkout import BaseCheckoutTestCase

CHECKBOXES = 'You need to check all checkboxes on the bottom of the page.'
INCOMPLETE = 'The payment information you entered was incomplete.'
TOTAL_CHANGED = 'the order total has changed'


class PayAndPlaceTest(BaseCheckoutTestCase, TestCase):
    def setUp(self):
        super().setUp()
        self.event.settings.confirm_texts = LazyI18nStringList([LazyI18nString({'en': 'I agree'})])
        with scopes_disabled():
            self.position = CartPosition.objects.create(
                event=self.event, cart_id=self.session_key, item=self.ticket,
                price=23, expires=now() + timedelta(minutes=10)
            )
        self.url = '/%s/%s/checkout/payment/' % (self.orga.slug, self.event.slug)
        self.confirm_url = '/%s/%s/checkout/confirm/' % (self.orga.slug, self.event.slug)

    def pay(self, **fields):
        data = {
            'payment': 'banktransfer',
            'confirm_confirm_text_0': 'yes',
            'place_order': '1',
            'shown_total': '23.00',
        }
        data.update(fields)
        return self.client.post(self.url, {k: v for k, v in data.items() if v is not None})

    def orders(self):
        with scopes_disabled():
            return list(Order.objects.all())

    def test_pay_post_places_order_with_method_and_confirmation(self):
        response = self.pay()
        orders = self.orders()
        assert len(orders) == 1
        assert response.status_code == 302
        assert '/order/%s/%s/' % (orders[0].code, orders[0].secret) in response['Location']
        with scopes_disabled():
            assert orders[0].payments.get().provider == 'banktransfer'
            assert orders[0].total == 23
            assert not CartPosition.objects.filter(id=self.position.id).exists()

    def test_pay_post_with_a_method_fee_places_the_order(self):
        self.event.settings.set('payment_banktransfer__fee_abs', '1.00')
        response = self.pay()
        orders = self.orders()
        assert len(orders) == 1 and orders[0].total == 24
        assert response.status_code == 302

    def test_pay_post_without_checkbox_is_refused(self):
        self.event.settings.set('payment_testdummy__enabled', True)
        response = self.pay(confirm_confirm_text_0=None)
        assert self.orders() == []
        assert response.status_code == 200
        assert CHECKBOXES in response.content.decode()
        assert response.context['selected'] == 'banktransfer'
        doc = BeautifulSoup(response.content.decode(), 'lxml')
        assert doc.select_one('input[name="payment"][value="banktransfer"]').has_attr('checked')

    def test_single_method_is_chosen_already(self):
        response = self.client.get(self.url)
        assert response.context['selected'] == 'banktransfer'
        doc = BeautifulSoup(response.content.decode(), 'lxml')
        assert doc.select_one('input[name="payment"][value="banktransfer"]').has_attr('checked')

    def test_pay_page_has_confirmations_and_total(self):
        self.event.settings.set('testdummy_confirm_content', True)
        response = self.client.get(self.url)
        assert list(response.context['confirm_messages']) == ['confirm_text_0']
        assert response.context['shown_total'] == '23.00'
        assert response.context['cart']['total'] == 23
        assert 'Test dummy notice' in response.context['confirm_page_content']

    def test_pay_post_with_expired_cart_and_no_quota_is_refused(self):
        self.quota_tickets.size = 0
        self.quota_tickets.save()
        with scopes_disabled():
            CartPosition.objects.filter(id=self.position.id).update(expires=now() - timedelta(minutes=10))
        response = self.pay()
        assert self.orders() == []
        assert response.status_code == 302 and response['Location'].endswith(self.url)
        # pretix takes the sold-out line out of the basket, so the pay page
        # sends the buyer on to the event page, which shows the message.
        follow = self.client.get(response['Location'], follow=True)
        assert any('no longer available' in str(m) for m in follow.context['messages'])

    def test_pay_post_with_changed_total_is_refused(self):
        # The basket changed in another tab while the pay page was open.
        response = self.pay(shown_total='20.00')
        assert self.orders() == []
        assert response.status_code == 302 and response['Location'].endswith(self.url)
        follow = self.client.get(response['Location'])
        assert any(TOTAL_CHANGED in str(m) for m in follow.context['messages'])

    def test_pay_post_without_a_total_is_refused(self):
        response = self.pay(shown_total=None)
        assert self.orders() == []
        assert response.status_code == 302 and response['Location'].endswith(self.url)

    def test_redirect_provider_goes_to_confirm_step(self):
        self.event.settings.set('payment_testdummy__enabled', True)
        self.event.settings.set('testdummy_redirect_prepare', True)
        response = self.pay(payment='testdummy')
        assert self.orders() == []
        assert response.status_code == 302 and response['Location'] == '/x/'

    def test_pay_post_without_place_order_keeps_two_steps(self):
        response = self.pay(place_order=None)
        assert self.orders() == []
        assert response.status_code == 302 and response['Location'].endswith(self.confirm_url)
        response = self.client.post(self.confirm_url, {'confirm_confirm_text_0': 'yes'})
        assert len(self.orders()) == 1

    def test_pay_post_with_earlier_step_incomplete_redirects_there(self):
        self.event.settings.set('testdummy_extra_step', True)
        response = self.pay()
        assert self.orders() == []
        assert response.status_code == 302
        assert response['Location'].endswith('/%s/%s/checkout/testdummy_extra/' % (self.orga.slug, self.event.slug))

    def gift_card(self, value):
        gc = self.orga.issued_gift_cards.create(currency="EUR")
        gc.transactions.create(value=value, acceptor=self.orga)
        return gc

    def test_pay_post_with_a_partial_gift_card_asks_for_the_remainder(self):
        gc = self.gift_card(20)
        response = self.pay(payment='giftcard', **{'payment_giftcard-code': gc.secret})
        assert self.orders() == []
        assert response.status_code == 302 and response['Location'].endswith(self.url)

    def test_pay_post_with_a_gift_card_covering_all_places_the_order(self):
        gc = self.gift_card(30)
        response = self.pay(payment='giftcard', **{'payment_giftcard-code': gc.secret})
        orders = self.orders()
        assert len(orders) == 1 and response.status_code == 302
        with scopes_disabled():
            assert orders[0].payments.get().provider == 'giftcard'
            assert orders[0].status == Order.STATUS_PAID

    def test_pay_post_with_an_invalid_payment_session_is_refused(self):
        self.event.settings.set('payment_testdummy__enabled', True)
        self.event.settings.set('testdummy_invalid_session', True)
        response = self.pay(payment='testdummy')
        assert self.orders() == []
        assert response.status_code == 302 and response['Location'].endswith(self.url)
        follow = self.client.get(response['Location'])
        assert any(INCOMPLETE in str(m) for m in follow.context['messages'])

    def finished(self, value):
        result = mock.Mock(id='abc-123', state='SUCCESS', info=value)
        result.ready.return_value = True
        result.successful.return_value = True
        return mock.patch('pretix.base.views.tasks.get_task_result', return_value=result)

    @override_settings(HAS_CELERY=True)
    def test_pay_result_after_the_basket_is_gone_leads_to_the_order(self):
        # With Celery the post answers with the payment step's waiting page;
        # by the time the task has placed the order the basket is empty, and
        # the waiting page still has to lead to the order.
        self.pay()
        order = self.orders()[0]
        with self.finished({'order_id': order.pk}):
            response = self.client.get(self.url + '?async_id=abc-123')
        assert response.status_code == 302
        assert '/order/%s/%s/' % (order.code, order.secret) in response['Location']

    @override_settings(HAS_CELERY=True)
    def test_pay_result_as_json_after_the_basket_is_gone_leads_to_the_order(self):
        # The shop's script (asynctask.js) asks for the result as JSON.
        self.pay()
        order = self.orders()[0]
        with self.finished({'order_id': order.pk}):
            response = self.client.get(self.url + '?async_id=abc-123&ajax=1')
        assert response.status_code == 200
        assert response.json()['ready'] is True
        assert '/order/%s/%s/' % (order.code, order.secret) in response.json()['redirect']
