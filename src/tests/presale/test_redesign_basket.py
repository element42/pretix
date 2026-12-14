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
The basket in the shop's new look: the header's time left, total and count,
the pop-up behind it, and the basket page it links to. Each line is a form
that sets its count through ``event.cart.set``, so it works without scripts.
"""
from datetime import timedelta
from decimal import Decimal
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import CartPosition, Item, OrderFee, Quota, Voucher

from .test_event import EventTestMixin


class BasketTest(EventTestMixin, TestCase):
    @scopes_disabled()
    def setUp(self):
        super().setUp()
        self.ticket = Item.objects.create(event=self.event, name='Early bird', default_price=Decimal('12.00'))
        self.quota = Quota.objects.create(event=self.event, name='Tickets', size=100)
        self.quota.items.add(self.ticket)

    @property
    def url(self):
        return '/%s/%s/' % (self.orga.slug, self.event.slug)

    def add_to_cart(self, data):
        self.client.post(self.url + 'cart/add', data, follow=True)

    def get(self, path=''):
        response = self.client.get(self.url + path)
        assert response.status_code == 200
        return BeautifulSoup(response.render().content if hasattr(response, 'render') else response.content,
                             'lxml')

    def line(self, doc, name):
        lines = [li for li in doc.select('.basket-line') if name in li.select_one('.what').get_text()]
        assert len(lines) == 1, [li.get_text(' ', strip=True) for li in doc.select('.basket-line')]
        return lines[0]

    def test_basket_page_lists_lines_fees_and_total(self):
        self.add_to_cart({'item_%d' % self.ticket.pk: '2'})
        fee = OrderFee(fee_type=OrderFee.FEE_TYPE_SERVICE, value=Decimal('2.50'), tax_value=Decimal('0.00'))
        with mock.patch('pretix.presale.views.get_fees', return_value=[fee]):
            doc = self.get('cart/')
        main = doc.select_one('main')
        line = self.line(main, 'Early bird')
        assert '24.00' in line.select_one('.price').get_text()
        costs = main.select_one('.costs').get_text(' ', strip=True)
        assert 'Service fee' in costs and '2.50' in costs
        total = main.select_one('.total-bar').get_text(' ', strip=True)
        assert 'Total' in total and '26.50' in total
        checkout = main.select_one('a.btn-main')
        assert checkout['href'] == self.url + 'checkout/start'
        assert len(main.select('.btn-main')) == 1

    def test_basket_lists_gift_cards_applied_to_it(self):
        with scopes_disabled():
            gc = self.orga.issued_gift_cards.create(secret='GIFTCARD', currency=self.event.currency)
            gc.transactions.create(value=Decimal('5.00'), acceptor=self.orga)
        self.add_to_cart({'item_%d' % self.ticket.pk: '2'})
        self.client.post(self.url + 'cart/voucher', {'voucher': 'GIFTCARD'}, follow=True)
        for basket in (self.get('cart/').select_one('main .basket'), self.get().select_one('#cart-dialog .basket')):
            payments = basket.select_one('.payments').get_text(' ', strip=True)
            assert 'Gift card' in payments and '5.00' in payments

    def test_widget_may_frame_the_basket_and_the_voucher_page(self):
        with scopes_disabled():
            Voucher.objects.create(event=self.event, code='FRIEND', item=self.ticket)
        widget = self.url + 'w/aaaaaaaaaaaaaaaa/'
        assert 'X-Frame-Options' not in self.client.get(widget + 'cart/')
        response = self.client.get(widget + 'redeem?voucher=FRIEND&iframe=1', follow=True)
        assert response.status_code == 200
        assert 'X-Frame-Options' not in response
        assert self.client.session.get('iframe_session') is True

    def test_basket_shows_event_image_and_date(self):
        path = default_storage.save('logo.png', ContentFile(b'\x89PNG'))
        self.event.settings.set('logo_image', 'file://' + path)
        self.add_to_cart({'item_%d' % self.ticket.pk: '1'})
        head = self.get('cart/').select_one('main .basket-event')
        assert head.select_one('img')['src']
        text = head.get_text(' ', strip=True)
        assert '30C3' in text and str(self.event.date_from.year) in text

    def test_empty_basket_says_so_and_links_back(self):
        main = self.get('cart/').select_one('main')
        assert 'Your cart is empty.' in main.select_one('.empty-state').get_text()
        assert main.select_one('a.btn-main')['href'] == self.url
        assert main.select('.basket-line') == []

    def test_line_buttons_post_set_with_neighbouring_counts(self):
        with scopes_disabled():
            shirt = Item.objects.create(event=self.event, name='Shirt', default_price=Decimal('20.00'))
            self.quota.items.add(shirt)
        self.add_to_cart({'item_%d' % self.ticket.pk: '2', 'item_%d' % shirt.pk: '1'})
        doc = self.get('cart/')

        line = self.line(doc, 'Early bird')
        form = line.select_one('form')
        assert form['method'] == 'post'
        action = urlsplit(form['action'])
        assert action.path == self.url + 'cart/set'
        assert parse_qs(action.query)['next'] == [self.url + 'cart/']
        assert form.select_one('input[name="csrfmiddlewaretoken"]') is not None
        field = 'item_%d' % self.ticket.pk
        values = sorted(b['value'] for b in form.select('button[name="%s"]' % field))
        assert values == ['1', '3']

        shirt_form = self.line(doc, 'Shirt').select_one('form')
        buttons = {b['value']: b for b in shirt_form.select('button[name="item_%d"]' % shirt.pk)}
        assert set(buttons) == {'0', '2'}
        assert buttons['0'].select_one('.fa-trash-can') is not None

    def test_voucher_line_keeps_its_voucher(self):
        with scopes_disabled():
            voucher = Voucher.objects.create(event=self.event, item=self.ticket, code='FRIEND',
                                             price_mode='set', value=Decimal('10.00'), max_usages=5)
        self.add_to_cart({'item_%d' % self.ticket.pk: '1'})
        self.add_to_cart({'item_%d' % self.ticket.pk: '2', '_voucher_code': voucher.code})
        doc = self.get('cart/')
        lines = [li for li in doc.select('main .basket-line') if 'Early bird' in li.get_text()]
        assert len(lines) == 2
        codes = {}
        for li in lines:
            hidden = li.select_one('input[name="_voucher_code"]')
            codes[hidden['value'] if hidden else ''] = li
        assert set(codes) == {'', 'FRIEND'}
        assert '20.00' in codes['FRIEND'].select_one('.price').get_text()
        values = sorted(b['value'] for b in codes['FRIEND'].select('button[name="item_%d"]' % self.ticket.pk))
        assert values == ['1', '3']

    def voucher_lines(self, code):
        doc = self.get('cart/')
        return [li for li in doc.select('main .basket-line')
                if li.select_one('input[name="_voucher_code"][value="%s"]' % code)]

    def test_voucher_lines_stop_at_the_vouchers_uses_left(self):
        # A link for up to 4 tickets on a quota (preregistration's personal link),
        # one use already in an order: 3 left, all in the cart over two products.
        with scopes_disabled():
            late = Item.objects.create(event=self.event, name='Late', default_price=Decimal('15.00'))
            self.quota.items.add(late)
            voucher = Voucher.objects.create(event=self.event, quota=self.quota, code='LINK', max_usages=4)
            Voucher.objects.filter(pk=voucher.pk).update(redeemed=1)
        self.add_to_cart({'item_%d' % self.ticket.pk: '2', '_voucher_code': 'LINK'})
        self.add_to_cart({'item_%d' % late.pk: '1', '_voucher_code': 'LINK'})
        lines = self.voucher_lines('LINK')
        assert len(lines) == 2
        for li in lines:
            # No + at all on a line that can hold one, a disabled one otherwise.
            plus = li.select_one('button.plus')
            assert plus is None or plus.has_attr('disabled'), li.get_text(' ', strip=True)
            assert li.select_one('output') is not None

    def test_voucher_line_adds_while_uses_are_left(self):
        with scopes_disabled():
            Voucher.objects.create(event=self.event, quota=self.quota, code='LINK', max_usages=4)
        self.add_to_cart({'item_%d' % self.ticket.pk: '3', '_voucher_code': 'LINK'})
        [li] = self.voucher_lines('LINK')
        plus = li.select_one('button.plus')
        assert not plus.has_attr('disabled') and plus['value'] == '4'
        # What + posts is taken: the line holds 4, and then + stops.
        self.client.post(self.url + 'cart/set', {'item_%d' % self.ticket.pk: '4', '_voucher_code': 'LINK'})
        [li] = self.voucher_lines('LINK')
        assert li.select_one('output').get_text(strip=True) == '4'
        assert li.select_one('button.plus').has_attr('disabled')

    def test_header_shows_time_left_total_and_count(self):
        self.add_to_cart({'item_%d' % self.ticket.pk: '2'})
        header = self.get().select_one('header.shop-header')
        link = header.select_one('a.basket-status')
        assert link['data-dialog'] == 'cart-dialog'
        assert link.select_one('.count').get_text(strip=True) == '2'
        assert '24.00' in link.get_text()
        time = link.select_one('time[data-expires]')
        assert 25 * 60 < int(time['data-expires']) <= 30 * 60
        assert time.get_text(strip=True) in ('30:00', '29:59', '29:58')

    def test_free_price_line_keeps_its_amount_and_mixed_amounts_only_remove(self):
        with scopes_disabled():
            self.ticket.free_price = True
            self.ticket.save()
        pk = self.ticket.pk
        self.add_to_cart({'item_%d' % pk: '2', 'price_%d' % pk: '15.00'})
        line = self.line(self.get('cart/'), 'Early bird')
        assert line.select_one('input[name="price_%d"]' % pk)['value'] == '15.00'
        assert [b['value'] for b in line.select('button')] == ['1', '3']
        # pretix's cart/add (the widget, series and seating pages) can add the
        # same product at another amount; event.cart.set would reprice them all.
        self.add_to_cart({'item_%d' % pk: '1', 'price_%d' % pk: '20.00'})
        line = self.line(self.get('cart/'), 'Early bird')
        assert [b['value'] for b in line.select('button')] == ['0']
        assert line.select_one('output').get_text(strip=True) == '3'
        assert '50.00' in line.select_one('.price').get_text()

    def test_header_without_cart_shows_no_timer(self):
        doc = self.get()
        assert doc.select_one('a.basket-status') is None
        assert doc.select_one('time[data-expires]') is None
        assert doc.select_one('dialog#cart-dialog') is None

    def test_basket_link_works_without_scripts(self):
        self.add_to_cart({'item_%d' % self.ticket.pk: '2'})
        doc = self.get()
        assert doc.select_one('a.basket-status')['href'] == self.url + 'cart/'
        dialog = doc.select_one('dialog#cart-dialog')
        assert self.line(dialog, 'Early bird') is not None
        assert dialog.select_one('a.btn-main')['href'] == self.url + 'checkout/start'
        page = self.get('cart/')
        assert self.line(page, 'Early bird') is not None
        assert page.select_one('dialog#cart-dialog') is None
        assert page.select('[style]') == []
        assert any('pretixpresale/shop/js/countdown.js' in s['src']
                   for s in page.select('script[type="module"][src]'))

    def test_event_page_reserves_as_its_steppers_count(self):
        # Without a basket yet, the event page still loads basket.js and the
        # countdown, and marks its form for basket.js: each stepper change
        # sets the basket in the background, and the header's basket appears.
        doc = self.get()
        assert doc.select_one('a.basket-status') is None
        sources = [s['src'] for s in doc.select('script[type="module"][src]')]
        assert any('pretixpresale/shop/js/basket.js' in s for s in sources)
        assert any('pretixpresale/shop/js/countdown.js' in s for s in sources)
        form = doc.select_one('form[data-live-basket]')
        assert form is not None
        assert form.select_one('.stepper input[name="item_%d"]' % self.ticket.pk) is not None

    def test_basket_pages_load_the_script_that_changes_lines_in_place(self):
        # basket.js sends a line's – and + in the background and swaps in the
        # new basket, so the pop-up stays open; without it the forms post.
        self.add_to_cart({'item_%d' % self.ticket.pk: '2'})
        for doc in (self.get(), self.get('cart/')):
            assert any('pretixpresale/shop/js/basket.js' in s['src']
                       for s in doc.select('script[type="module"][src]'))

    # The basket's voucher lines leave out the uses other carts hold and this
    # basket's seats, as the cart service does; expired lines hold none.

    def link_voucher(self, uses):
        with scopes_disabled():
            return Voucher.objects.create(event=self.event, quota=self.quota, code='LINK', max_usages=uses)

    def held(self, voucher, cart_id, expires_in=10, seat=None):
        with scopes_disabled():
            CartPosition.objects.create(
                event=self.event, cart_id=cart_id, item=self.ticket, price=12, voucher=voucher, seat=seat,
                expires=now() + timedelta(minutes=expires_in), max_extend=now() + timedelta(minutes=60),
            )

    def own_cart_id(self):
        with scopes_disabled():
            return CartPosition.objects.filter(event=self.event).exclude(cart_id='someone-else').first().cart_id

    def plus(self):
        [li] = self.voucher_lines('LINK')
        return li.select_one('button.plus')

    def test_other_carts_hold_the_rest(self):
        v = self.link_voucher(4)
        self.add_to_cart({'item_%d' % self.ticket.pk: '1', '_voucher_code': 'LINK'})
        self.held(v, 'someone-else')
        self.held(v, 'someone-else')
        self.held(v, 'someone-else')
        # The line's maximum is its one ticket: no + at all.
        assert self.plus() is None

    def test_other_carts_expired_lines_hold_nothing(self):
        v = self.link_voucher(4)
        self.add_to_cart({'item_%d' % self.ticket.pk: '1', '_voucher_code': 'LINK'})
        for _ in range(3):
            self.held(v, 'someone-else', expires_in=-1)
        assert not self.plus().has_attr('disabled')

    def test_a_seat_takes_its_use(self):
        v = self.link_voucher(2)
        self.add_to_cart({'item_%d' % self.ticket.pk: '1', '_voucher_code': 'LINK'})
        with scopes_disabled():
            seat = self.event.seats.create(seat_guid='A1', seat_label='A1', product=self.ticket)
        self.held(v, self.own_cart_id(), seat=seat)
        # The line's maximum is its one ticket: no + at all.
        assert self.plus() is None

    def test_an_expired_seat_takes_none(self):
        v = self.link_voucher(2)
        self.add_to_cart({'item_%d' % self.ticket.pk: '1', '_voucher_code': 'LINK'})
        with scopes_disabled():
            seat = self.event.seats.create(seat_guid='A1', seat_label='A1', product=self.ticket)
        self.held(v, self.own_cart_id(), expires_in=-1, seat=seat)
        assert not self.plus().has_attr('disabled')
