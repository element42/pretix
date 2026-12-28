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
Setting the basket's quantities (``cart/set``): the basket's steppers post the
quantity each product should have, and the cart is brought to it. Lines are
matched by product, variation and voucher; pretix's checks apply as for adding.
"""
from datetime import timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup
from django.contrib.messages import get_messages
from django.test import TestCase
from django.utils.timezone import now
from django_scopes import scopes_disabled
from tests.presale.test_cart import CartTestMixin

from pretix.base.models import CartPosition, Item, Voucher


class CartSetTest(CartTestMixin, TestCase):
    def url(self):
        return '/%s/%s/cart/set' % (self.orga.slug, self.event.slug)

    def post(self, data):
        return self.client.post(self.url(), data, follow=True)

    def position(self, item=None, minutes_ago=0, expires_in=10, price=23, **kwargs):
        with scopes_disabled():
            return CartPosition.objects.create(
                event=self.event, cart_id=self.session_key, item=item or self.ticket, price=price,
                expires=now() + timedelta(minutes=expires_in),
                max_extend=now() + 10 * self.cart_reservation_time,
                datetime=now() - timedelta(minutes=minutes_ago), **kwargs
            )

    def lines(self, **filters):
        with scopes_disabled():
            return list(CartPosition.objects.filter(
                cart_id=self.session_key, event=self.event, **filters
            ).order_by('datetime', 'pk'))

    def assertBackOnEventPage(self, response):
        self.assertRedirects(response, '/%s/%s/?require_cookie=true' % (self.orga.slug, self.event.slug),
                             target_status_code=200)

    def test_set_more_adds_the_difference(self):
        first = self.position()
        response = self.post({'item_%d' % self.ticket.id: '3'})
        self.assertBackOnEventPage(response)
        lines = self.lines(item=self.ticket)
        assert len(lines) == 3
        assert lines[0].pk == first.pk

    def test_set_fewer_removes_newest(self):
        oldest = self.position(minutes_ago=3)
        self.position(minutes_ago=2)
        self.position(minutes_ago=1)
        self.post({'item_%d' % self.ticket.id: '1'})
        assert [p.pk for p in self.lines()] == [oldest.pk]

    def test_set_zero_empties_that_product_only(self):
        self.position()
        shirt = self.position(item=self.shirt, variation=self.shirt_red, price=14)
        self.post({'item_%d' % self.ticket.id: '0'})
        assert [p.pk for p in self.lines()] == [shirt.pk]

    def test_set_variation_counts_that_variation(self):
        red = self.position(item=self.shirt, variation=self.shirt_red, price=14)
        self.post({'variation_%d_%d' % (self.shirt.id, self.shirt_blue.id): '1'})
        lines = self.lines(item=self.shirt)
        assert len(lines) == 2 and lines[0].pk == red.pk and lines[1].variation == self.shirt_blue

    def test_set_over_quota_keeps_what_fits_with_message(self):
        self.position()
        response = self.post({'item_%d' % self.ticket.id: '7'})
        assert len(self.lines(item=self.ticket)) == 5
        assert 'alert-danger' in response.rendered_content
        assert 'quantity you selected' in response.rendered_content

    def test_set_over_max_per_order_is_refused(self):
        self.ticket.max_per_order = 2
        self.ticket.save()
        first = self.position()
        response = self.post({'item_%d' % self.ticket.id: '3'})
        assert [p.pk for p in self.lines()] == [first.pk]
        assert 'more than 2 items' in response.rendered_content

    def test_set_lowering_below_max_per_order_is_allowed(self):
        self.ticket.max_per_order = 2
        self.ticket.save()
        self.position(minutes_ago=2)
        self.position(minutes_ago=1)
        self.post({'item_%d' % self.ticket.id: '1'})
        assert len(self.lines()) == 1

    def test_set_with_voucher_sets_only_voucher_lines(self):
        with scopes_disabled():
            v = Voucher.objects.create(item=self.ticket, event=self.event, max_usages=10)
        plain = self.position(minutes_ago=2)
        self.position(minutes_ago=1, voucher=v)
        self.post({'item_%d' % self.ticket.id: '3', '_voucher_code': v.code})
        assert len(self.lines(voucher=v)) == 3
        assert [p.pk for p in self.lines(voucher__isnull=True)] == [plain.pk]

    def test_set_with_voucher_code_in_other_case_matches(self):
        with scopes_disabled():
            v = Voucher.objects.create(item=self.ticket, event=self.event, max_usages=10, code='HEADSTART1')
        self.position(voucher=v)
        self.post({'item_%d' % self.ticket.id: '2', '_voucher_code': 'headstart1'})
        assert len(self.lines(voucher=v)) == 2

    def test_set_from_event_page_leaves_voucher_lines(self):
        with scopes_disabled():
            v = Voucher.objects.create(item=self.ticket, event=self.event, max_usages=10)
        self.position(minutes_ago=2)
        voucher_line = self.position(minutes_ago=1, voucher=v)
        self.post({'item_%d' % self.ticket.id: '0'})
        assert [p.pk for p in self.lines()] == [voucher_line.pk]

    def test_set_with_blocking_voucher_link_reserves(self):
        self.quota_tickets.size = 1
        self.quota_tickets.save()
        with scopes_disabled():
            v = Voucher.objects.create(item=self.ticket, event=self.event, block_quota=True, max_usages=1)
        # The voucher holds the quota's only ticket: without it, there is none.
        response = self.post({'item_%d' % self.ticket.id: '1'})
        assert self.lines() == [] and 'alert-danger' in response.rendered_content
        self.post({'item_%d' % self.ticket.id: '1', '_voucher_code': v.code})
        assert len(self.lines(voucher=v)) == 1

    def test_set_with_nonblocking_voucher_link_follows_quota(self):
        self.quota_tickets.size = 0
        self.quota_tickets.save()
        with scopes_disabled():
            v = Voucher.objects.create(item=self.ticket, event=self.event, max_usages=1)
        response = self.post({'item_%d' % self.ticket.id: '1', '_voucher_code': v.code})
        assert self.lines() == [] and 'alert-danger' in response.rendered_content

    def test_set_free_price_new_amount_replaces_lines(self):
        self.ticket.free_price = True
        self.ticket.save()
        self.post({'item_%d' % self.ticket.id: '2', 'price_%d' % self.ticket.id: '24.00'})
        before = self.lines()
        assert [p.price for p in before] == [Decimal('24.00')] * 2
        self.post({'item_%d' % self.ticket.id: '2', 'price_%d' % self.ticket.id: '30.00'})
        after = self.lines()
        assert [p.price for p in after] == [Decimal('30.00')] * 2
        assert not {p.pk for p in before} & {p.pk for p in after}

    def test_set_free_price_same_amount_keeps_lines(self):
        self.ticket.free_price = True
        self.ticket.save()
        self.post({'item_%d' % self.ticket.id: '1', 'price_%d' % self.ticket.id: '24.00'})
        before = [p.pk for p in self.lines()]
        self.post({'item_%d' % self.ticket.id: '2', 'price_%d' % self.ticket.id: '24'})
        after = self.lines()
        assert after[0].pk == before[0] and [p.price for p in after] == [Decimal('24.00')] * 2

    def amount_alone(self, amount, **more):
        # As the row of a free price sold once per order posts it (shop/product.html).
        return self.post({'_amount_only': 'item_%d' % self.ticket.id, 'price_%d' % self.ticket.id: amount, **more})

    def test_set_amount_alone_orders_one_at_that_amount(self):
        self.ticket.free_price = True
        self.ticket.max_per_order = 1
        self.ticket.save()
        self.amount_alone('24.00')
        assert [p.price for p in self.lines()] == [Decimal('24.00')]
        self.amount_alone('30')
        assert [p.price for p in self.lines()] == [Decimal('30.00')]

    def test_set_amount_alone_empty_or_zero_orders_nothing(self):
        self.ticket.free_price = True
        self.ticket.max_per_order = 1
        self.ticket.save()
        for nothing in ('', ' ', '0', '0.00', '0,00'):
            self.amount_alone(nothing)
            assert self.lines() == [], repr(nothing)
        for nothing in ('', '0'):
            self.amount_alone('24.00')
            assert len(self.lines()) == 1
            self.amount_alone(nothing)
            assert self.lines() == [], repr(nothing)

    def test_set_amount_alone_left_out_keeps_the_other_products(self):
        # The page leaves out an amount under the lowest price.
        self.ticket.free_price = True
        self.ticket.max_per_order = 1
        self.ticket.save()
        self.post({'_amount_only': 'item_%d' % self.ticket.id,
                   'variation_%d_%d' % (self.shirt.id, self.shirt_red.id): '1'})
        assert [p.item for p in self.lines()] == [self.shirt]

    def test_set_amount_alone_under_the_lowest_price_is_refused(self):
        # pretix would raise it to the lowest price, which nobody chose.
        self.ticket.free_price = True
        self.ticket.max_per_order = 1
        self.ticket.save()
        self.amount_alone('30.00')
        response = self.amount_alone('22.99')
        assert 'Enter at least €23.00.' in response.rendered_content
        assert [p.price for p in self.lines()] == [Decimal('30.00')]
        self.amount_alone('23')
        assert [p.price for p in self.lines()] == [Decimal('23.00')]

    def test_set_amount_alone_compares_with_the_net_price_the_page_shows(self):
        self.ticket.free_price = True
        self.ticket.max_per_order = 1
        self.ticket.save()
        self.event.settings.display_net_prices = True
        with scopes_disabled():
            lowest = self.ticket.tax(price=self.ticket.default_price, base_price_is='auto').net
        assert lowest < self.ticket.default_price
        self.amount_alone(str(lowest - Decimal('0.01')))
        assert self.lines() == []
        self.amount_alone(str(lowest))
        assert len(self.lines()) == 1

    def test_set_amount_alone_rounded_to_zero_orders_nothing(self):
        self.ticket.free_price = True
        self.ticket.default_price = Decimal('0.00')
        self.ticket.save()
        self.amount_alone('0.001')
        assert self.lines() == []

    def test_set_amount_alone_of_a_variation(self):
        with scopes_disabled():
            self.shirt.free_price = True
            self.shirt.max_per_order = 1
            self.shirt.save()
        key = '%d_%d' % (self.shirt.id, self.shirt_red.id)
        self.post({'_amount_only': 'variation_' + key, 'price_' + key: '20'})
        assert [(p.variation, p.price) for p in self.lines()] == [(self.shirt_red, Decimal('20.00'))]
        response = self.post({'_amount_only': 'variation_' + key, 'price_' + key: '1'})
        assert 'Enter at least' in response.rendered_content
        assert [p.price for p in self.lines()] == [Decimal('20.00')]
        assert self.client.post(self.url(), {'_amount_only': 'variation_5'}).status_code == 302

    def test_set_amount_alone_leaves_a_voucher_line(self):
        self.ticket.free_price = True
        self.ticket.max_per_order = 1
        self.ticket.save()
        with scopes_disabled():
            v = Voucher.objects.create(item=self.ticket, event=self.event)
        self.position(voucher=v)
        self.amount_alone('')
        assert len(self.lines(voucher=v)) == 1

    def test_set_amount_alone_refuses_words(self):
        self.ticket.free_price = True
        self.ticket.save()
        response = self.amount_alone('abc')
        assert self.lines() == [] and 'alert-danger' in response.rendered_content

    def test_set_free_price_on_a_used_up_voucher_keeps_the_ticket(self):
        # The voucher's only use is this cart's line: replacing the line at a
        # new price frees that use for the new one.
        self.ticket.free_price = True
        self.ticket.save()
        with scopes_disabled():
            v = Voucher.objects.create(item=self.ticket, event=self.event, max_usages=1)
        self.post({'item_%d' % self.ticket.id: '1', 'price_%d' % self.ticket.id: '24.00', '_voucher_code': v.code})
        assert [p.price for p in self.lines(voucher=v)] == [Decimal('24.00')]
        self.post({'item_%d' % self.ticket.id: '1', 'price_%d' % self.ticket.id: '30.00', '_voucher_code': v.code})
        assert [p.price for p in self.lines(voucher=v)] == [Decimal('30.00')]

    def test_set_after_expiry_reserves_again_without_doubling(self):
        self.position(minutes_ago=2, expires_in=-5)
        self.position(minutes_ago=1, expires_in=-5)
        self.post({'item_%d' % self.ticket.id: '2'})
        lines = self.lines()
        assert len(lines) == 2 and all(p.expires > now() for p in lines)
        self.post({'item_%d' % self.ticket.id: '3'})
        assert len(self.lines()) == 3

    def test_set_nothing_in_empty_cart_returns_with_error(self):
        for data in ({}, {'item_%d' % self.ticket.id: '0'}):
            response = self.post(data)
            self.assertBackOnEventPage(response)
            assert 'You did not select any products.' in response.rendered_content
            assert self.lines() == []

    def test_set_twice_same_post_changes_nothing(self):
        data = {'item_%d' % self.ticket.id: '2', 'variation_%d_%d' % (self.shirt.id, self.shirt_red.id): '1'}
        self.post(data)
        before = [(p.pk, p.price, p.item_id, p.variation_id) for p in self.lines()]
        assert len(before) == 3
        self.post(data)
        assert [(p.pk, p.price, p.item_id, p.variation_id) for p in self.lines()] == before

    def test_set_rejects_negative_numbers(self):
        self.position()
        response = self.post({'item_%d' % self.ticket.id: '-1'})
        assert 'positive numbers' in response.rendered_content
        assert len(self.lines()) == 1

    def test_set_on_the_way_to_the_checkout_says_nothing_about_the_cart(self):
        # The basket shows its own change; "Your cart has been updated" on the
        # first checkout step only tells the buyer what they just did.
        base = '/%s/%s/' % (self.orga.slug, self.event.slug)
        response = self.client.post(self.url() + '?next=' + base + 'checkout/start',
                                    {'item_%d' % self.ticket.id: '1'}, follow=True)
        assert response.redirect_chain[-1][0].startswith(base + 'checkout/questions/')
        assert len(self.lines()) == 1
        assert [str(m) for m in response.context['messages']] == []


class CartSetDatesTest(CartTestMixin, TestCase):
    def test_a_date_that_ended_goes_with_its_message_and_the_rest_is_set(self):
        # The commit itself takes the ended date's line out: no other task's change.
        self.event.has_subevents = True
        self.event.save()
        with scopes_disabled():
            ended, open_ = [
                self.event.subevents.create(name=name, date_from=now(), active=True, presale_end=end)
                for name, end in (('Ended', now() - timedelta(days=1)), ('Open', None))
            ]
            for date in (ended, open_):
                quota = self.event.quotas.create(name='Q', size=5, subevent=date)
                quota.items.add(self.ticket)
            CartPosition.objects.create(event=self.event, cart_id=self.session_key, item=self.ticket, price=23,
                                        expires=now() + timedelta(minutes=10), subevent=ended)
        response = self.client.post('/%s/%s/cart/set?next=/x' % (self.orga.slug, self.event.slug), {
            'item_%d' % self.ticket.pk: '2', 'subevent': str(open_.pk),
        })
        with scopes_disabled():
            assert {p.subevent_id for p in CartPosition.objects.filter(cart_id=self.session_key)} == {open_.pk}
            assert CartPosition.objects.filter(cart_id=self.session_key).count() == 2
        messages = [str(m) for m in get_messages(response.wsgi_request)]
        assert any('ended' in m for m in messages), messages


class VoucherLinkInOwnCartTest(CartTestMixin, TestCase):
    """The voucher page sets the cart (event.cart.set), so the voucher's places
    in the buyer's own cart are theirs to change, not used up."""
    url = CartSetTest.url
    position = CartSetTest.position
    lines = CartSetTest.lines

    def link(self, code):
        return '/%s/%s/redeem?voucher=%s' % (self.orga.slug, self.event.slug, code)

    def voucher(self):
        with scopes_disabled():
            return Voucher.objects.create(item=self.ticket, event=self.event, max_usages=2, code='LINK')

    def test_link_page_opens_with_all_its_uses_in_your_cart(self):
        v = self.voucher()
        self.position(voucher=v)
        self.position(voucher=v)
        response = self.client.get(self.link(v.code), follow=True)
        assert response.redirect_chain == []
        assert response.status_code == 200
        assert 'currently locked' not in response.rendered_content

    def test_link_page_refuses_when_another_cart_holds_its_uses(self):
        v = self.voucher()
        with scopes_disabled():
            for _ in range(2):
                CartPosition.objects.create(
                    event=self.event, cart_id='someone-else', item=self.ticket, price=23, voucher=v,
                    expires=now() + timedelta(minutes=10), max_extend=now() + timedelta(minutes=60),
                )
        response = self.client.get(self.link(v.code), follow=True)
        assert response.redirect_chain[-1][0] == '/%s/%s/?voucher_invalid' % (self.orga.slug, self.event.slug)
        assert 'currently locked' in response.rendered_content

    def test_more_than_the_link_allows_comes_back_to_the_link_page(self):
        v = self.voucher()
        self.position(voucher=v)
        self.position(voucher=v)
        response = self.client.post(
            self.url() + '?next_error=' + self.link(v.code).replace('?', '%3F').replace('=', '%3D'),
            {'item_%d' % self.ticket.id: '3', '_voucher_code': v.code}, follow=True)
        assert response.redirect_chain[-1][0].startswith(self.link(v.code))
        assert response.status_code == 200
        assert len(self.lines(voucher=v)) == 2

    def test_link_page_steppers_add_no_more_than_the_link_has_left(self):
        with scopes_disabled():
            v = Voucher.objects.create(event=self.event, max_usages=3, code='LINK')
            self.position(voucher=v)
            self.position(voucher=v)
        response = self.client.get(self.link(v.code))
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        steppers = {i['name']: i for i in doc.select('input[type=number]')}
        ticket = steppers['item_%d' % self.ticket.id]
        assert (ticket['value'], ticket['max']) == ('2', '3')
        shirt = steppers['variation_%d_%d' % (self.shirt.id, self.shirt_blue.id)]
        assert (shirt['value'], shirt['max']) == ('0', '1')

    def test_link_page_gives_its_script_the_uses_and_each_rows_own_limit(self):
        # stepper.js shares the uses as the counts change: a row adds no more
        # than the uses minus the other rows' counts, nor more than its own limit.
        self.ticket.max_per_order = 2
        self.ticket.save()
        with scopes_disabled():
            v = Voucher.objects.create(event=self.event, max_usages=3, code='LINK')
            self.position(voucher=v)
        doc = BeautifulSoup(self.client.get(self.link(v.code)).rendered_content, 'lxml')
        [form] = doc.select('form[data-voucher-uses]')
        assert form['data-voucher-uses'] == '3'
        steppers = {i['name']: i for i in form.select('input[type=number]')}
        assert steppers['item_%d' % self.ticket.id]['data-own-max'] == '2'
        assert steppers['variation_%d_%d' % (self.shirt.id, self.shirt_blue.id)]['data-own-max'] == '2'

    def test_event_page_steppers_share_nothing(self):
        doc = BeautifulSoup(self.client.get('/%s/%s/' % (self.orga.slug, self.event.slug)).rendered_content, 'lxml')
        assert doc.select('[data-voucher-uses]') == []
        assert doc.select('[data-own-max]') == []

    def test_link_pages_basket_comes_back_to_the_link_page(self):
        # basket.js takes the counts from the page a basket change comes back
        # to; without the voucher in it, that is the voucher form, with no steppers.
        v = self.voucher()
        self.position(voucher=v)
        doc = BeautifulSoup(self.client.get(self.link(v.code)).rendered_content, 'lxml')
        forms = doc.select('#cart-dialog form[action*="/cart/"]')
        assert forms
        for form in forms:
            query = parse_qs(urlparse(form['action']).query)
            assert query['next'] == query['next_error'] == [self.link(v.code)]


class VoucherUsesHeldElsewhereTest(CartTestMixin, TestCase):
    """A voucher page's limits leave out the uses the cart service will not
    give: other carts' unexpired lines, and this cart's lines without a
    stepper (a seat, or a product the page no longer lists)."""
    url = CartSetTest.url
    position = CartSetTest.position
    link = VoucherLinkInOwnCartTest.link

    def voucher(self, uses=4):
        with scopes_disabled():
            return Voucher.objects.create(event=self.event, max_usages=uses, code='LINK')

    def elsewhere(self, voucher, count, expires_in=10):
        with scopes_disabled():
            for _ in range(count):
                CartPosition.objects.create(
                    event=self.event, cart_id='someone-else', item=self.ticket, price=23, voucher=voucher,
                    expires=now() + timedelta(minutes=expires_in), max_extend=now() + timedelta(minutes=60),
                )

    def page(self, code='LINK'):
        response = self.client.get(self.link(code))
        assert response.status_code == 200, response.get('Location')
        return BeautifulSoup(response.rendered_content, 'lxml')

    def steppers(self, doc):
        return {i['name']: i for i in doc.select('input[type=number]')}

    def test_other_carts_hold_uses(self):
        v = self.voucher()
        self.elsewhere(v, 3)
        doc = self.page()
        assert doc.select_one('form[data-voucher-uses]') is None  # one use left: a choice of one
        assert doc.select('input.choice')

    def test_other_carts_hold_uses_from_the_steppers(self):
        v = self.voucher()
        self.elsewhere(v, 2)
        doc = self.page()
        assert doc.select_one('form[data-voucher-uses]')['data-voucher-uses'] == '2'
        assert self.steppers(doc)['item_%d' % self.ticket.id]['max'] == '2'

    def test_other_carts_expired_lines_hold_nothing(self):
        v = self.voucher()
        self.elsewhere(v, 3, expires_in=-1)
        doc = self.page()
        assert doc.select_one('form[data-voucher-uses]')['data-voucher-uses'] == '4'

    def test_a_line_the_page_does_not_show_takes_its_use(self):
        v = self.voucher()
        with scopes_disabled():
            gone = Item.objects.create(event=self.event, name='Gone', default_price=5, active=False)
        self.position(item=gone, voucher=v)
        self.position(item=gone, voucher=v)
        doc = self.page()
        # The script shares what is left among the rows it sees.
        assert doc.select_one('form[data-voucher-uses]')['data-voucher-uses'] == '2'
        assert self.steppers(doc)['item_%d' % self.ticket.id]['max'] == '2'

    def test_a_seat_with_the_voucher_takes_its_use(self):
        v = self.voucher()
        with scopes_disabled():
            seat = self.event.seats.create(seat_guid='A1', seat_label='A1', product=self.ticket)
        self.position(voucher=v, seat=seat)
        doc = self.page()
        assert doc.select_one('form[data-voucher-uses]')['data-voucher-uses'] == '3'
        assert self.steppers(doc)['item_%d' % self.ticket.id]['max'] == '3'

    def test_one_use_in_your_basket_is_the_choice_shown(self):
        v = self.voucher(uses=1)
        self.position(voucher=v)
        doc = self.page()
        choices = {i['value']: i for i in doc.select('input.choice')}
        assert len(choices) > 1
        assert choices['item_%d' % self.ticket.id].has_attr('checked')
        assert [k for k, i in choices.items() if i.has_attr('checked')] == ['item_%d' % self.ticket.id]

    def test_your_own_basket_holding_the_uses_says_so(self):
        v = self.voucher(uses=2)
        self.position(voucher=v)
        self.position(voucher=v)
        response = self.client.post('/%s/%s/cart/add' % (self.orga.slug, self.event.slug), {
            'item_%d' % self.ticket.id: '1', '_voucher_code': v.code,
        }, follow=True)
        text = response.rendered_content
        assert 'Your cart already holds all the tickets this voucher code allows.' in text
        assert 'currently locked' not in text

    def refused(self, code='LINK'):
        response = self.client.get(self.link(code), follow=True)
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        assert 'voucher_invalid' in response.redirect_chain[-1][0]
        return ' '.join(a.get_text(' ', strip=True) for a in doc.select('.alert-danger'))

    def test_last_use_on_your_own_seat_says_so(self):
        # Nothing on the page could be chosen: the page refuses, saying why.
        v = self.voucher(uses=1)
        with scopes_disabled():
            seat = self.event.seats.create(seat_guid='A1', seat_label='A1', product=self.ticket)
        self.position(voucher=v, seat=seat)
        assert 'Your cart already holds all the tickets this voucher code allows.' in self.refused()

    def test_last_use_elsewhere_and_on_your_seat_is_locked(self):
        v = self.voucher(uses=2)
        self.elsewhere(v, 1)
        with scopes_disabled():
            seat = self.event.seats.create(seat_guid='A1', seat_label='A1', product=self.ticket)
        self.position(voucher=v, seat=seat)
        assert 'currently locked' in self.refused()

    def test_last_use_on_a_line_the_page_does_not_show(self):
        # Room for one, held by an own line of a product no longer listed: no
        # choice to offer, and the page says the basket holds the uses.
        v = self.voucher(uses=2)
        self.elsewhere(v, 1)
        with scopes_disabled():
            gone = Item.objects.create(event=self.event, name='Gone', default_price=5, active=False)
        self.position(item=gone, voucher=v)
        doc = self.page()
        assert not doc.select('input.choice')
        notes = ' '.join(a.get_text(' ', strip=True) for a in doc.select('.alert-info'))
        assert ("The rest of this voucher code's tickets are in your cart or reserved in other carts."
                in notes)
        # Nothing to choose: no rows, no button, no sentence offering products.
        assert doc.select_one('form[data-voucher-uses]') is None and not doc.select('input[type=number]')
        assert doc.select_one('#btn-add-to-cart') is None
        assert 'allows you to buy one of the following products' not in doc.get_text(' ')

    def test_every_use_on_your_lines_the_page_does_not_show(self):
        v = self.voucher(uses=1)
        with scopes_disabled():
            gone = Item.objects.create(event=self.event, name='Gone', default_price=5, active=False)
        self.position(item=gone, voucher=v)
        doc = self.page()
        notes = ' '.join(a.get_text(' ', strip=True) for a in doc.select('.alert-info'))
        assert 'Your cart already holds all the tickets this voucher code allows.' in notes
        assert doc.select_one('#btn-add-to-cart') is None

    def test_after_the_sale_end_an_unknown_code_says_it_is_unknown(self):
        self.event.presale_end = now() - timedelta(days=1)
        self.event.save()
        assert 'This voucher code is not known in our database.' in self.refused('NOPE')

    def test_after_the_sale_end_a_code_held_elsewhere_says_the_sale_has_ended(self):
        # Not "try again in 30 minutes": after the end there is no later.
        v = self.voucher(uses=1)
        self.elsewhere(v, 1)
        self.event.presale_end = now() - timedelta(days=1)
        self.event.save()
        assert 'The booking period for this event has ended.' in self.refused()

    def test_room_for_several_vouchers_is_one_query(self):
        from pretix.presale.shop_products import voucher_rooms
        a = self.voucher(uses=4)
        with scopes_disabled():
            b = Voucher.objects.create(event=self.event, max_usages=2, code='OTHER')
        self.elsewhere(a, 1)
        self.elsewhere(b, 2)
        with scopes_disabled(), self.assertNumQueries(1):
            rooms = voucher_rooms(self.event, [a, b], 'mine')
        assert rooms == {a.pk: 3, b.pk: 0}


class BasketReturnTest(CartTestMixin, TestCase):
    """The basket's forms come back to the page they are on, without the
    parameters a cart action adds or a refused voucher leaves."""
    link = VoucherLinkInOwnCartTest.link
    position = CartSetTest.position

    def basket_set_action(self, path):
        doc = BeautifulSoup(self.client.get(path).rendered_content, 'lxml')
        [form] = [f for f in doc.select('#cart-dialog form') if '/cart/set' in f['action']][:1]
        return form['action']

    def test_basket_actions_keep_one_require_cookie(self):
        with scopes_disabled():
            v = Voucher.objects.create(event=self.event, max_usages=4, code='LINK')
        self.position(voucher=v)
        path = self.link(v.code)
        for count in (2, 3, 4):
            action = self.basket_set_action(path)
            query = parse_qs(urlparse(action).query)
            assert 'require_cookie' not in query['next'][0] and 'require_cookie' not in query['next_error'][0]
            response = self.client.post(action, {'item_%d' % self.ticket.id: str(count), '_voucher_code': 'LINK'},
                                        follow=True)
            path = response.redirect_chain[-1][0]
            assert path.count('require_cookie') == 1, path
            assert 'voucher=LINK' in path

    def test_basket_leaves_out_a_refused_vouchers_mark(self):
        self.position()
        action = self.basket_set_action('/%s/%s/?voucher_invalid&cart_id=x&take_cart_id=y&keep=1'
                                        % (self.orga.slug, self.event.slug))
        query = parse_qs(urlparse(action).query)
        assert query['next'] == query['next_error'] == ['/%s/%s/?keep=1' % (self.orga.slug, self.event.slug)]

    def test_the_voucher_pages_form_comes_back_without_added_parameters(self):
        with scopes_disabled():
            Voucher.objects.create(event=self.event, max_usages=4, code='LINK')
        path = self.link('LINK') + '&require_cookie=true&voucher_invalid'
        doc = BeautifulSoup(self.client.get(path).rendered_content, 'lxml')
        action = doc.select_one('form[data-voucher-uses]')['action']
        assert parse_qs(urlparse(action).query)['next_error'] == [self.link('LINK')]
