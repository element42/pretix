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
"""
A blocked ticket gives its holder the reason a plugin names through
``orderposition_blocked_display``; a block no plugin explains is left out
of ``OrderPosition.blocked_display_reasons`` and the page keeps pretix's
"This ticket is blocked.".
"""
from bs4 import BeautifulSoup
from django_scopes import scopes_disabled

from pretix.base.models import Order

from .test_orders import BaseOrdersTest


class BlockedReasonTest(BaseOrdersTest):
    def setUp(self):
        super().setUp()
        self.event.settings.set('ticket_download', True)
        del self.event.settings['ticket_download_date']
        self.order.status = Order.STATUS_PAID
        self.order.save()
        # tests.testdummy explains the block 'testdummy:resold' as "Resold".
        self.event.plugins = 'tests.testdummy'
        self.event.save()

    def block(self, *names):
        with scopes_disabled():
            self.ticket_pos.blocked = list(names)
            self.ticket_pos.save()

    def test_reason_named_by_a_plugin_is_listed(self):
        self.block('testdummy:resold')
        with scopes_disabled():
            assert [str(r) for r in self.ticket_pos.blocked_display_reasons] == ['Resold']

    def test_unblocked_ticket_has_no_reasons(self):
        with scopes_disabled():
            assert self.ticket_pos.blocked_display_reasons == []

    def test_unexplained_block_is_left_out(self):
        self.block('testdummy:resold', 'unexplained')
        with scopes_disabled():
            assert [str(r) for r in self.ticket_pos.blocked_display_reasons] == ['Resold']
        self.block('unexplained')
        with scopes_disabled():
            assert self.ticket_pos.blocked_display_reasons == []

    def test_order_page_shows_the_reason_and_no_download(self):
        self.block('testdummy:resold')
        url = '/%s/%s/order/%s/%s/' % (self.orga.slug, self.event.slug, self.order.code, self.order.secret)
        response = self.client.get(url)
        assert response.status_code == 200
        content = response.content.decode()
        assert 'Resold' in content
        assert 'This ticket is blocked.' not in content
        doc = BeautifulSoup(content, 'lxml')
        assert not doc.select('main form.download-btn-form')
        assert 'download/%d/' % self.ticket_pos.pk not in content
