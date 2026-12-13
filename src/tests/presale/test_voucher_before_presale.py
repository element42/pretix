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

from bs4 import BeautifulSoup
from django.test import TestCase
from django.utils.timezone import now
from django_scopes import scopes_disabled
from tests.presale.test_cart import CartTestMixin
from tests.presale.test_checkout import BaseCheckoutTestCase

from pretix.base.models import CartPosition, Order, Voucher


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


class CheckoutBeforeStartTest(BeforeStartMixin, BaseCheckoutTestCase, TestCase):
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
