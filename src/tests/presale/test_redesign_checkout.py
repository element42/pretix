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
from django.contrib.sessions.backends.db import SessionStore
from django.test import TestCase, override_settings
from django.utils.timezone import now
from django_scopes import scopes_disabled
from i18nfield.strings import LazyI18nString

from pretix.base.models import CartPosition, Order
from pretix.base.models.orders import CheckoutSession
from pretix.base.services.orders import OrderError, perform_order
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
            # Every cart filled through the shop has one (CartManager.commit).
            CheckoutSession.objects.create(
                event=self.event, cart_id=self.session_key, sales_channel=self.orga.sales_channels.get(identifier='web'),
            )
        self.url = '/%s/%s/checkout/payment/' % (self.orga.slug, self.event.slug)
        self.confirm_url = '/%s/%s/checkout/confirm/' % (self.orga.slug, self.event.slug)

    def pay(self, **fields):
        data = {
            'payment': 'banktransfer',
            'confirm_confirm_text_0': 'yes',
            'place_order': '1',
            'shown_total': '23.00',
            'placement': 'pay-form',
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
    def test_the_waiting_page_goes_on_by_itself(self):
        result = mock.Mock(id='abc-123', state='PENDING', info=None)
        result.ready.return_value = False
        with mock.patch('pretix.base.views.tasks.get_task_result', return_value=result):
            doc = BeautifulSoup(self.client.get(self.url + '?async_id=abc-123').content, 'lxml')
        scripts = [script['src'] for script in doc.select('script[type=module][src]')]
        assert 'pretixpresale/shop/js/task.js' in scripts[0]
        assert any('pretixpresale/shop/js/waiting.js' in src for src in scripts)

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

    def assert_leads_to(self, response, order):
        assert response.status_code == 302
        assert '/order/%s/%s/' % (order.code, order.secret) in response['Location']

    def test_paying_again_leads_to_the_order_just_placed(self):
        # The buyer pressed "Pay" twice; the browser shows the second answer.
        self.pay()
        [order] = self.orders()
        self.assert_leads_to(self.pay(), order)
        assert len(self.orders()) == 1

    def test_confirming_again_leads_to_the_order_just_placed(self):
        self.pay(place_order=None)
        data = {'confirm_confirm_text_0': 'yes', 'placement': 'confirm-form'}
        self.client.post(self.confirm_url, data)
        [order] = self.orders()
        self.assert_leads_to(self.client.post(self.confirm_url, data), order)
        assert len(self.orders()) == 1

    def test_each_form_that_places_an_order_has_its_own_number(self):
        self.pay(place_order=None)
        for url in (self.url, self.confirm_url):
            numbers = {
                BeautifulSoup(self.client.get(url).content, 'lxml').select_one('input[name=placement]')['value']
                for _ in range(2)
            }
            assert len(numbers) == 2 and all(len(n) == 32 for n in numbers)

    def test_paying_again_before_the_first_answer_was_read_leads_to_the_order(self):
        # With Celery the first post only queued the task, and the browser
        # dropped its answer: the session still has the ordered basket.
        queued = []

        def later(args=(), kwargs=None, **options):
            queued.append((args, kwargs))
            # Stored by now, not at the end of this request: a second press may be on its way.
            assert SessionStore(self.client.session.session_key)['placements'] == {'pay-form': self.session_key}
            result = mock.Mock(id='abc-123')
            result.ready.return_value = False
            return result

        with mock.patch.object(perform_order, 'apply_async', side_effect=later):
            self.pay()
            self.pay()
        assert len(queued) == 2
        first, second = [perform_order.apply(args=args, kwargs=kwargs).get() for args, kwargs in queued]
        [order] = self.orders()
        assert first['order_id'] == second['order_id'] == order.pk
        self.assert_leads_to(self.pay(), order)
        assert len(self.orders()) == 1

    def queued_order(self):
        """What the pay post hands to the task that places the order."""
        kwargs = {}

        def later(args, **options):
            kwargs.update(options['kwargs'], event=args[0])
            result = mock.Mock(id='abc-123')
            result.ready.return_value = False
            return result

        with mock.patch.object(perform_order, 'apply_async', side_effect=later):
            self.pay()
        return kwargs

    def test_a_repeated_order_is_not_refused_by_a_plugin_that_wants_positions(self):
        kwargs = self.queued_order()
        first = perform_order.apply(kwargs=dict(kwargs)).get()

        def refuse(*args, positions, **kwargs):
            if not positions.exists():
                raise OrderError('No positions.')
        with mock.patch('pretix.base.services.orders.validate_order.send', side_effect=refuse):
            assert perform_order.apply(kwargs=dict(kwargs)).get() == first

    def test_a_repeated_order_mails_and_logs_once(self):
        kwargs = self.queued_order()
        perform_order.apply(kwargs=dict(kwargs)).get()
        [order] = self.orders()
        with scopes_disabled():
            logged = order.all_logentries().count()
        perform_order.apply(kwargs=dict(kwargs)).get()
        with scopes_disabled():
            assert order.all_logentries().count() == logged
            assert order.payments.count() == 1

    def set_quantity(self, count=1):
        """Fills the current cart as the event page does. Returns its ID."""
        self.client.post('/%s/%s/cart/set?next=/x' % (self.orga.slug, self.event.slug),
                         {'item_%d' % self.ticket.pk: str(count)})
        cart_id = self.client.session['current_cart_event_{}'.format(self.event.pk)]
        with scopes_disabled():
            assert CartPosition.objects.filter(cart_id=cart_id).count() == count
        return cart_id

    def back_to_the_ordered_cart(self):
        """As if the answer that gave the visitor a new cart was never read."""
        session = self.client.session
        session['carts'] = {self.session_key: {}}
        session['current_cart_event_{}'.format(self.event.pk)] = self.session_key
        session.save()

    def expire(self, cart_id):
        with scopes_disabled():
            CartPosition.objects.filter(cart_id=cart_id).update(expires=now() - timedelta(minutes=1))

    def pay_past_the_questions(self, **fields):
        with mock.patch('pretix.presale.checkoutflow.QuestionsStep.is_completed', return_value=True):
            return self.pay(**fields)

    def test_new_tickets_in_an_ordered_basket_are_a_new_order(self):
        self.pay()
        [first] = self.orders()
        self.back_to_the_ordered_cart()
        assert self.set_quantity() == self.session_key
        response = self.pay_past_the_questions(placement='second-form')
        assert len(self.orders()) == 2
        [second] = [o for o in self.orders() if o.pk != first.pk]
        self.assert_leads_to(response, second)

    def test_a_second_purchase_that_sold_out_does_not_lead_to_the_first(self):
        self.pay()
        self.expire(self.set_quantity())
        self.quota_tickets.size = 0
        self.quota_tickets.save()
        for _ in range(2):
            response = self.pay_past_the_questions(placement='second-form')
            assert response.status_code == 302 and '/order/' not in response['Location']
        assert len(self.orders()) == 1

    def test_a_second_purchase_released_in_another_tab_does_not_lead_to_the_first(self):
        for same_cart in (False, True):
            with self.subTest(same_cart=same_cart):
                if not self.orders():
                    self.pay()
                if same_cart:
                    self.back_to_the_ordered_cart()
                self.expire(self.set_quantity())
                self.client.get('/%s/%s/' % (self.orga.slug, self.event.slug))
                response = self.pay(placement='second-form')
                assert response.status_code == 302 and '/order/' not in response['Location']

    def test_an_old_pay_page_leads_to_its_order_and_not_to_a_new_one(self):
        # The browser's back button, after new tickets went into the basket.
        self.pay()
        [first] = self.orders()
        cart_id = self.set_quantity()
        self.assert_leads_to(self.pay_past_the_questions(), first)
        assert len(self.orders()) == 1
        with scopes_disabled():
            assert CartPosition.objects.filter(cart_id=cart_id).count() == 1

    def test_the_answer_asked_for_twice_keeps_the_way_to_the_order(self):
        self.pay()
        [order] = self.orders()
        with override_settings(HAS_CELERY=True), self.finished({'order_id': order.pk}):
            for _ in range(2):
                self.client.get(self.url + '?async_id=abc-123&ajax=1')
        self.assert_leads_to(self.pay(), order)

    def test_another_visitor_is_not_led_to_the_order(self):
        self.pay()
        for path in ('', 'w/abcdefghijklmnop/'):
            url = '/%s/%s/%scheckout/payment/?take_cart_id=%s' % (self.orga.slug, self.event.slug, path, self.session_key)
            response = self.client_class().post(url, {'place_order': '1', 'placement': 'pay-form'})
            assert response.status_code == 302 and '/order/' not in response['Location']

    def test_after_the_logout_the_browser_is_not_led_to_the_order(self):
        self.orga.settings.customer_accounts = True
        with scopes_disabled():
            customer = self.orga.customers.create(email='john@example.org', is_verified=True, is_active=True)
            customer.set_password('foo')
            customer.save()
        self.client.post('/%s/account/login' % self.orga.slug, {'email': 'john@example.org', 'password': 'foo'})
        session = self.client.session
        session['carts'][self.session_key].update(
            {'customer': customer.pk, 'customer_cart_tied_to_login': True, 'customer_mode': 'login'})
        session.save()
        self.pay()
        [order] = self.orders()
        self.assert_leads_to(self.pay(), order)
        self.client.get('/%s/account/logout' % self.orga.slug)
        response = self.pay()
        assert response.status_code == 302 and '/order/' not in response['Location']

    def test_opening_the_checkout_after_the_order_says_the_basket_is_empty(self):
        self.pay()
        response = self.client.get(self.url)
        assert response.status_code == 302 and '/order/' not in response['Location']

    def test_a_deleted_order_is_not_led_to(self):
        self.pay()
        with scopes_disabled():
            CheckoutSession.objects.update(session_data={'order': 0, 'positions': [self.position.pk], 'placement': 'pay-form'})
        response = self.pay()
        assert response.status_code == 302 and '/order/' not in response['Location']

    def test_an_ordered_basket_keeps_no_personal_data(self):
        with scopes_disabled():
            customer = self.orga.customers.create(email='john@example.org')
            CheckoutSession.objects.update(customer=customer, session_data={'email': 'john@example.org'})
        self.pay()
        with scopes_disabled():
            session = CheckoutSession.objects.get(cart_id=self.session_key)
            [order] = Order.objects.all()
            assert session.customer is None
            assert session.session_data == {
                'order': order.pk, 'positions': [self.position.pk], 'placement': 'pay-form',
            }
