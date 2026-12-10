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
Three signals give the shop's product list and waiting list a plugin's text:
``item_price_note`` (a line next to a price), ``item_listing_overrides`` (the
state words and whether the price shows) and ``waitinglist_info`` (the lines
the waiting list shows instead of pretix's explanation). The receivers in
``tests.testdummy`` answer only when their setting is on.
"""
from decimal import Decimal

from django.test import TestCase
from django_scopes import scopes_disabled

from pretix.base.models import Item, Quota

from .test_event import EventTestMixin


class ShopSignalsTest(EventTestMixin, TestCase):
    @scopes_disabled()
    def setUp(self):
        super().setUp()
        self.event.plugins = 'tests.testdummy'
        self.event.save()
        self.event.settings.set('waiting_list_enabled', True)
        self.ticket = Item.objects.create(event=self.event, name='Early-bird ticket', default_price=Decimal('12.00'))
        self.shirt = Item.objects.create(event=self.event, name='Shirt', default_price=Decimal('20.00'))
        prop = self.shirt.variations.create(value='Large')
        quota = Quota.objects.create(event=self.event, name='Open', size=10)
        quota.items.add(self.ticket, self.shirt)
        quota.variations.add(prop)
        self.sold_out = Item.objects.create(event=self.event, name='Late ticket', default_price=Decimal('15.00'))
        Quota.objects.create(event=self.event, name='Gone', size=0).items.add(self.sold_out)
        self.voucher = self.event.vouchers.create(code='HEADSTART')

    def listed(self, path=''):
        response = self.client.get('/%s/%s/%s' % (self.orga.slug, self.event.slug, path))
        assert response.status_code == 200
        return {
            item.pk: item
            for category, items in response.context['items_by_category']
            for item in items
        }

    def waiting_list(self, query):
        response = self.client.get('/%s/%s/waitinglist/?%s' % (self.orga.slug, self.event.slug, query))
        assert response.status_code == 200
        return response.context

    def test_price_note_reaches_item(self):
        self.event.settings.set('testdummy_price_note', True)
        items = self.listed()
        assert items[self.ticket.pk].price_notes == ['Fee for Early-bird ticket']
        variation = items[self.shirt.pk].available_variations[0]
        assert variation.price_notes == ['Fee for Shirt – Large']

    def test_price_note_reaches_voucher_page(self):
        self.event.settings.set('testdummy_price_note', True)
        self.event.settings.set('testdummy_listing', True)
        items = self.listed('redeem?voucher=HEADSTART')
        assert items[self.ticket.pk].price_notes == ['Fee for Early-bird ticket']
        assert items[self.ticket.pk].listing == {'state': 'Soon', 'show_price': False}

    def test_listing_overrides_merge_and_hide_price(self):
        self.event.settings.set('testdummy_listing', True)
        items = self.listed()
        # The first receiver gives a state and shows the price; the second,
        # later in order, hides it.
        assert items[self.ticket.pk].listing == {'state': 'Soon', 'show_price': False}
        assert items[self.shirt.pk].available_variations[0].listing == {'state': 'Soon', 'show_price': False}

    def test_listing_ignores_an_answer_that_is_no_dictionary(self):
        self.event.settings.set('testdummy_listing', True)
        self.event.settings.set('testdummy_listing_text', True)
        items = self.listed()
        assert items[self.ticket.pk].listing == {'state': 'Soon', 'show_price': False}

    def test_waitinglist_info_replaces_explanation(self):
        self.event.settings.set('testdummy_waitinglist_info', True)
        context = self.waiting_list('item=%d' % self.sold_out.pk)
        assert context['waitinglist_info'] == ['Waiting for Late ticket']

    def test_waitinglist_info_without_a_chosen_item(self):
        self.event.settings.set('testdummy_waitinglist_info', True)
        assert self.waiting_list('')['waitinglist_info'] == ['Waiting for any product']

    def test_waitinglist_info_with_a_malformed_query(self):
        # A superscript two is a digit to str.isdigit, but no number to int.
        self.event.settings.set('testdummy_waitinglist_info', True)
        assert self.waiting_list('item=%C2%B2')['waitinglist_info'] == ['Waiting for any product']
        context = self.waiting_list('item=%d&var=%%C2%%B2' % self.sold_out.pk)
        assert context['waitinglist_info'] == ['Waiting for Late ticket']

    def test_no_receivers_change_nothing(self):
        items = self.listed()
        assert items[self.ticket.pk].price_notes == [] and items[self.ticket.pk].listing == {}
        variation = items[self.shirt.pk].available_variations[0]
        assert variation.price_notes == [] and variation.listing == {}
        assert self.waiting_list('item=%d' % self.sold_out.pk)['waitinglist_info'] == []
