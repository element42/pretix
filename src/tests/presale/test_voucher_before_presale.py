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
A voucher that allows buying before the sale start: its products can be put in
the cart, checked out and ordered before the event's presale period starts. The
end of the presale period, the products' own times and the voucher's validity
still apply, and a cart before the start holds only such vouchers' lines.
"""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from bs4 import BeautifulSoup
from django.test import TestCase, override_settings
from django.utils.timezone import now
from django_scopes import scopes_disabled
from tests.presale.test_cart import CartTestMixin
from tests.presale.test_checkout import BaseCheckoutTestCase

from pretix.base.models import (
    CartPosition, Item, ItemAddOn, ItemCategory, Order, Quota, Voucher,
)
from pretix.base.services.cart import CartManager


class BeforeStartMixin:
    def setUp(self):
        super().setUp()
        self.event.presale_start = now() + timedelta(days=1)
        self.event.save()

    def voucher(self, allow=True, **kwargs):
        kwargs.setdefault('max_usages', 4)
        with scopes_disabled():
            return Voucher.objects.create(event=self.event, item=self.ticket,
                                          allow_before_presale_start=allow, **kwargs)


class AddonsMixin:
    """A workshop the ticket offers as an add-on; add-ons carry no voucher of their own."""
    def setUp(self):
        super().setUp()
        with scopes_disabled():
            category = ItemCategory.objects.create(name="Workshops", is_addon=True, event=self.event)
            self.workshop = Item.objects.create(event=self.event, name='Workshop', category=category, default_price=12)
            Quota.objects.create(event=self.event, name='Workshop', size=5).items.add(self.workshop)
            ItemAddOn.objects.create(base_item=self.ticket, addon_category=category)


class CartBeforeStartTest(BeforeStartMixin, CartTestMixin, TestCase):
    def add(self, voucher=None):
        data = {'item_%d' % self.ticket.id: '1'}
        if voucher:
            data['_voucher_code'] = voucher.code
        return self.client.post('/%s/%s/cart/add' % (self.orga.slug, self.event.slug), data, follow=True)

    def lines(self):
        with scopes_disabled():
            return CartPosition.objects.filter(cart_id=self.session_key, event=self.event).count()

    def test_cart_add_with_flagged_voucher_before_start(self):
        self.add(self.voucher())
        assert self.lines() == 1

    def test_cart_add_with_plain_voucher_before_start_is_refused(self):
        response = self.add(self.voucher(allow=False))
        assert 'not yet started' in response.content.decode()
        assert self.lines() == 0

    def test_cart_add_without_voucher_before_start_is_refused(self):
        self.add()
        assert self.lines() == 0

    def test_flagged_voucher_after_presale_end_is_refused(self):
        self.event.presale_start = now() - timedelta(days=2)
        self.event.presale_end = now() - timedelta(days=1)
        self.event.save()
        self.add(self.voucher())
        assert self.lines() == 0

    def test_flagged_voucher_respects_item_available_from(self):
        self.ticket.available_from = now() + timedelta(days=2)
        self.ticket.save()
        self.add(self.voucher())
        assert self.lines() == 0

    def test_expired_flagged_voucher_before_start_is_refused(self):
        self.add(self.voucher(valid_until=now() - timedelta(hours=1)))
        assert self.lines() == 0

    def test_removing_a_flagged_line_before_start(self):
        v = self.voucher()
        self.add(v)
        self.client.post('/%s/%s/cart/set' % (self.orga.slug, self.event.slug),
                         {'item_%d' % self.ticket.id: '0', '_voucher_code': v.code}, follow=True)
        assert self.lines() == 0

    def redeem(self, voucher):
        return self.client.get('/%s/%s/redeem' % (self.orga.slug, self.event.slug),
                               {'voucher': voucher.code}, follow=True)

    def test_redeem_page_with_flagged_voucher_has_steppers_before_start(self):
        doc = BeautifulSoup(self.redeem(self.voucher()).content.decode(), 'lxml')
        stepper = doc.select_one('input[name="item_%d"][type="number"]' % self.ticket.id)
        assert stepper is not None and not stepper.has_attr('disabled')
        assert doc.select_one('#btn-add-to-cart') is not None

    def test_redeem_page_with_plain_voucher_has_no_steppers_before_start(self):
        doc = BeautifulSoup(self.redeem(self.voucher(allow=False)).content.decode(), 'lxml')
        assert doc.select_one('#btn-add-to-cart') is None
        stepper = doc.select_one('input[name="item_%d"][type="number"]' % self.ticket.id)
        assert stepper is None or stepper.has_attr('disabled')


class AddonBeforeStartTest(AddonsMixin, BeforeStartMixin, CartTestMixin, TestCase):
    def test_add_on_to_a_flagged_line_before_start(self):
        with scopes_disabled():
            parent = CartPosition.objects.create(
                event=self.event, cart_id=self.session_key, item=self.ticket, price=Decimal('23.00'),
                expires=now() + timedelta(minutes=10), voucher=self.voucher(),
            )
            cm = CartManager(event=self.event, cart_id=self.session_key,
                             sales_channel=self.orga.sales_channels.get(identifier="web"))
            cm.set_addons([{'addon_to': parent.pk, 'item': self.workshop.pk, 'variation': None}])
            cm.commit()
            assert parent.addons.get().item == self.workshop


class CheckoutBeforeStartTest(AddonsMixin, BeforeStartMixin, BaseCheckoutTestCase, TestCase):
    def line(self, voucher=None):
        with scopes_disabled():
            return CartPosition.objects.create(
                event=self.event, cart_id=self.session_key, item=self.ticket, price=23,
                expires=now() + timedelta(minutes=10), voucher=voucher,
            )

    def orders(self):
        with scopes_disabled():
            return Order.objects.filter(event=self.event).count()

    def test_checkout_with_flagged_voucher_cart_before_start_reaches_payment(self):
        self.line(self.voucher())
        response = self.client.get('/%s/%s/checkout/start' % (self.orga.slug, self.event.slug), follow=True)
        assert '/checkout/' in response.redirect_chain[-1][0]

    def test_mixed_cart_before_start_is_refused(self):
        self.line(self.voucher())
        self.line()
        response = self.client.get('/%s/%s/checkout/start' % (self.orga.slug, self.event.slug), follow=True)
        assert '/checkout/' not in response.redirect_chain[-1][0]
        self._set_payment()
        self.client.post('/%s/%s/checkout/confirm/' % (self.orga.slug, self.event.slug), follow=True)
        assert self.orders() == 0

    def test_order_with_flagged_voucher_lines_before_start_is_placed(self):
        v = self.voucher()
        self.line(v)
        self.line(v)
        self._set_payment()
        response = self.client.post('/%s/%s/checkout/confirm/' % (self.orga.slug, self.event.slug), follow=True)
        assert len(BeautifulSoup(response.content.decode(), 'lxml').select('.thank-you')) == 1
        assert self.orders() == 1

    def test_order_with_plain_voucher_before_start_is_refused(self):
        self.line(self.voucher(allow=False))
        self._set_payment()
        self.client.post('/%s/%s/checkout/confirm/' % (self.orga.slug, self.event.slug), follow=True)
        assert self.orders() == 0

    def test_order_with_an_add_on_to_a_flagged_line_before_start_is_placed(self):
        parent = self.line(self.voucher())
        with scopes_disabled():
            CartPosition.objects.create(
                event=self.event, cart_id=self.session_key, item=self.workshop, price=12,
                expires=now() + timedelta(minutes=10), addon_to=parent,
            )
        self._set_payment()
        self.client.post('/%s/%s/checkout/confirm/' % (self.orga.slug, self.event.slug), follow=True)
        assert self.orders() == 1

    def finished(self, value):
        result = mock.Mock(id='abc-123', state='SUCCESS', info=value)
        result.ready.return_value = True
        result.successful.return_value = True
        return mock.patch('pretix.base.views.tasks.get_task_result', return_value=result)

    def place_before_start(self):
        v = self.voucher()
        self.line(v)
        self._set_payment()
        self.client.post('/%s/%s/checkout/confirm/' % (self.orga.slug, self.event.slug))
        with scopes_disabled():
            return Order.objects.get(event=self.event)

    @override_settings(HAS_CELERY=True)
    def test_order_result_after_the_cart_is_gone_before_start_leads_to_the_order(self):
        # With Celery the confirm post answers with a waiting page; by the time
        # the task has placed the order the cart is empty, before the sale start too.
        order = self.place_before_start()
        with self.finished({'order_id': order.pk}):
            response = self.client.get('/%s/%s/checkout/confirm/?async_id=abc-123' % (self.orga.slug, self.event.slug))
        assert response.status_code == 302
        assert '/order/%s/%s/' % (order.code, order.secret) in response['Location']

    @override_settings(HAS_CELERY=True)
    def test_order_result_as_json_after_the_cart_is_gone_before_start_leads_to_the_order(self):
        order = self.place_before_start()
        with self.finished({'order_id': order.pk}):
            response = self.client.get(
                '/%s/%s/checkout/confirm/?async_id=abc-123&ajax=1' % (self.orga.slug, self.event.slug))
        assert response.status_code == 200
        assert '/order/%s/%s/' % (order.code, order.secret) in response.json()['redirect']
