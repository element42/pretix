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
A basket's reservation running out. Once its time is up the basket is
emptied: the shop page shows it empty with a warning, and a checkout step
sends the buyer back to the shop page with that warning. The warning is a
message, so it goes once the buyer picks tickets again.
"""
from datetime import timedelta
from decimal import Decimal

from bs4 import BeautifulSoup
from django.test import TestCase
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import CartPosition, Item, Quota

from .test_event import EventTestMixin

EXPIRED = 'Your reservation has expired'


class ReservationExpiryTest(EventTestMixin, TestCase):
    @scopes_disabled()
    def setUp(self):
        super().setUp()
        self.ticket = Item.objects.create(event=self.event, name='Early bird', default_price=Decimal('12.00'))
        self.quota = Quota.objects.create(event=self.event, name='Tickets', size=100)
        self.quota.items.add(self.ticket)
        self.url = '/%s/%s/' % (self.orga.slug, self.event.slug)
        self.client.post(self.url + 'cart/add', {'item_%d' % self.ticket.pk: '2'})

    def positions(self):
        with scopes_disabled():
            return CartPosition.objects.filter(event=self.event)

    def expire(self):
        self.positions().update(expires=now() - timedelta(seconds=5))

    def warnings(self, response):
        doc = BeautifulSoup(response.content, 'lxml')
        return [a.get_text(' ', strip=True) for a in doc.select('.shop-messages .alert-warning')]

    def test_shop_page_empties_an_expired_basket_with_a_warning(self):
        self.expire()
        response = self.client.get(self.url)
        assert response.status_code == 200
        assert not self.positions().exists()
        assert any(EXPIRED in w for w in self.warnings(response))
        doc = BeautifulSoup(response.content, 'lxml')
        assert not doc.select('header time[data-expires]')

    def test_checkout_step_sends_an_expired_basket_back_to_the_shop(self):
        self.expire()
        response = self.client.get(self.url + 'checkout/questions/', follow=True)
        assert response.redirect_chain[-1][0].startswith(self.url + '?')
        assert not self.positions().exists()
        warnings = self.warnings(response)
        assert any(EXPIRED in w for w in warnings)
        assert not any('Your cart is empty' in w for w in warnings)

    def test_running_reservation_is_left_alone(self):
        response = self.client.get(self.url)
        assert self.positions().count() == 2
        assert not self.warnings(response)
        response = self.client.get(self.url + 'checkout/questions/')
        assert response.status_code == 200

    def test_warning_goes_once_tickets_are_picked_again(self):
        self.expire()
        self.client.get(self.url)
        self.client.post(self.url + 'cart/add', {'item_%d' % self.ticket.pk: '1'})
        response = self.client.get(self.url)
        assert self.positions().count() == 1
        assert not self.warnings(response)

    def test_form_sent_from_a_stale_page_keeps_pretixs_recheck(self):
        # Only page loads release the basket. A form sent from a page opened
        # before the time ran out (no scripts, or a tab that did not reload)
        # gets pretix's re-check: the tickets are still free, so it goes on.
        self.expire()
        response = self.client.post(self.url + 'checkout/questions/', {'email': 'buyer@example.org', 'email_repeat': 'buyer@example.org'})
        assert response.status_code == 302
        assert not response['Location'].startswith(self.url + '?')
        assert self.positions().count() == 2
