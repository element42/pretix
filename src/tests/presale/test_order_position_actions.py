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
A plugin puts its own buttons in a ticket's row on the order page, next to
the ticket's downloads, through ``order_position_actions``; the row shows
them also when the ticket has no download button, and the attendee's
position page leaves them out.
"""
from decimal import Decimal

from bs4 import BeautifulSoup
from django_scopes import scopes_disabled

from pretix.base.models import Order, OrderPosition

from .test_orders import BaseOrdersTest


class OrderPositionActionsTest(BaseOrdersTest):
    def setUp(self):
        super().setUp()
        self.event.settings.set('ticket_download', True)
        del self.event.settings['ticket_download_date']
        # tests.testdummy answers with an "Act <positionid>" chip while this is set.
        self.event.settings.set('testdummy_position_actions', True)
        with scopes_disabled():
            self.order.status = Order.STATUS_PAID
            self.order.save()

    def order_page(self):
        response = self.client.get(
            '/%s/%s/order/%s/%s/' % (self.orga.slug, self.event.slug, self.order.code, self.order.secret)
        )
        assert response.status_code == 200
        return BeautifulSoup(response.content.decode(), 'lxml')

    def ticket_row(self, doc):
        rows = [r for r in doc.select('main .rows .row') if 'Peter' in r.get_text()]
        assert len(rows) == 1
        return rows[0]

    def test_actions_stand_beside_the_downloads(self):
        row = self.ticket_row(self.order_page())
        downloads = row.select_one('.downloads')
        assert downloads.select('form.download-btn-form')
        action = downloads.select_one('a.btn-chip.testdummy-action')
        assert action.get_text(strip=True) == 'Act %d' % self.ticket_pos.positionid
        children = downloads.find_all(recursive=False)
        first_download = next(i for i, c in enumerate(children) if 'download-btn-form' in c.get('class', []))
        assert children.index(action) < first_download

    def test_actions_show_without_a_download_button(self):
        self.event.settings.set('ticket_download', False)
        row = self.ticket_row(self.order_page())
        assert not row.select('form.download-btn-form')
        assert row.select_one('.downloads a.testdummy-action')

    def test_no_actions_without_a_receiver_answering(self):
        self.event.settings.set('testdummy_position_actions', False)
        self.event.settings.set('ticket_download', False)
        row = self.ticket_row(self.order_page())
        assert not row.select('.downloads')

    def test_position_page_leaves_them_out(self):
        response = self.client.get('/%s/%s/ticket/%s/%s/%s/' % (
            self.orga.slug, self.event.slug, self.order.code, self.ticket_pos.positionid, self.ticket_pos.web_secret,
        ))
        assert response.status_code == 200
        assert 'testdummy-action' not in response.content.decode()

    def test_identical_tickets_get_a_row_and_an_action_each(self):
        # Without downloads pretix shows identical tickets as one row with a
        # count; the order page lists each, so each has its own action.
        self.event.settings.set('ticket_download', False)
        self.event.settings.set('attendee_names_asked', False)
        with scopes_disabled():
            self.ticket.questions.clear()
            twin = OrderPosition.objects.create(
                order=self.order, item=self.ticket, variation=None, price=Decimal("23"), positionid=3,
            )
        doc = self.order_page()
        actions = [a.get_text(strip=True) for a in doc.select('main .rows .row .downloads a.testdummy-action')]
        assert actions == ['Act %d' % self.ticket_pos.positionid, 'Act %d' % twin.positionid]
        assert '2 ×' not in doc.select_one('main section.rows').get_text()

    def test_a_failing_receiver_leaves_the_page_and_the_others(self):
        # tests.testdummy has a second receiver that raises while this is set.
        self.event.settings.set('testdummy_position_actions_raise', True)
        row = self.ticket_row(self.order_page())
        assert row.select_one('.downloads a.testdummy-action')

    def test_a_status_stands_under_the_ticket_name(self):
        # tests.testdummy answers with a status and an action while this is set.
        self.event.settings.set('testdummy_position_actions', False)
        self.event.settings.set('testdummy_position_status', True)
        row = self.ticket_row(self.order_page())
        assert [s.get_text(strip=True) for s in row.select('.what .sub') if 'Dummy status' in s.get_text()] == [
            'Dummy status <%d>' % self.ticket_pos.positionid,
        ]
        downloads = row.select_one('.downloads')
        assert 'Dummy status' not in downloads.get_text()
        assert downloads.select_one('a.testdummy-status-action')

    def test_an_order_action_shows_once_among_the_orders_buttons(self):
        self.event.settings.set('testdummy_position_status', True)
        self.event.settings.set('ticket_download', False)
        self.event.settings.set('attendee_names_asked', False)
        with scopes_disabled():
            self.ticket.questions.clear()
            OrderPosition.objects.create(order=self.order, item=self.ticket, variation=None, price=Decimal("23"),
                                         positionid=3)
        doc = self.order_page()
        found = doc.select('main a.testdummy-order-action')
        assert len(found) == 1
        holder = found[0].parent
        assert holder.name == 'div' and 'order-actions' in holder['class']
        # In the order's own row of buttons, right after "Change details".
        buttons = [b.get_text(strip=True) for b in holder.find_all(['a', 'button'], recursive=False)]
        assert buttons.index('Order action') == buttons.index('Change details') + 1
        assert len(doc.select('main .order-actions')) == 1

    def test_a_tone_colours_the_ticket_row(self):
        for tone in ('warning', 'danger'):
            self.event.settings.set('testdummy_position_tone', tone)
            row = self.ticket_row(self.order_page())
            assert 'row-' + tone in row['class']
            assert {'row-warning', 'row-danger'} - {'row-' + tone} & set(row['class']) == set()

    def test_no_tone_and_an_unknown_tone_leave_the_row_plain(self):
        row = self.ticket_row(self.order_page())
        assert not {'row-warning', 'row-danger'} & set(row['class'])
        self.event.settings.set('testdummy_position_tone', 'loud')
        row = self.ticket_row(self.order_page())
        assert not {'row-warning', 'row-danger'} & set(row['class'])
        assert 'row-loud' not in row['class']

    def test_the_strongest_of_two_tones_wins(self):
        for first, second in (('warning', 'danger'), ('danger', 'warning')):
            self.event.settings.set('testdummy_position_tone', first)
            self.event.settings.set('testdummy_position_second_tone', second)
            row = self.ticket_row(self.order_page())
            assert 'row-danger' in row['class'], (first, second)
            assert 'row-warning' not in row['class'], (first, second)


def test_tones_are_faint_tints_with_a_left_border():
    # The tints are the alerts' amber and red: faint, so the text keeps its
    # contrast on the dark look; rows have no hover state to restyle.
    import re

    from django.contrib.staticfiles import finders

    with open(finders.find('pretixpresale/shop/shop.build.css')) as f:
        css = f.read()
    for selector in ('.rows .row.row-warning', '.rows .row.row-danger'):
        rules = re.findall(re.escape(selector) + r'\{([^}]*)\}', css)
        assert rules, selector
        # Tailwind splits a colour with a fallback over several blocks.
        joined = ';'.join(rules)
        assert 'border-left-width:2px' in joined and 'background-color' in joined, (selector, rules)
    assert not re.findall(r'\.rows \.row:hover', css)


def _media_blocks(css):
    """The sheet's @media blocks, at any depth, as (prelude, body), found by
    balancing braces."""
    blocks, stack, last = [], [], 0
    for i, ch in enumerate(css):
        if ch == '{':
            stack.append((css[last:i], i + 1))
            last = i + 1
        elif ch == '}':
            prelude, start = stack.pop()
            if prelude.lstrip().startswith('@media'):
                blocks.append((prelude, css[start:i]))
            last = i + 1
        elif ch == ';':
            last = i + 1
    return blocks


def test_a_lone_order_button_spans_the_row():
    # The order's buttons are two columns from the small breakpoint: an odd
    # last one takes both, and a form's button fills its form.
    import re

    from django.contrib.staticfiles import finders

    with open(finders.find('pretixpresale/shop/shop.build.css')) as f:
        css = f.read()
    rules = re.findall(r'\.order-actions>:last-child:nth-child\(odd\)\{([^}]*)\}', css)
    assert rules and 'grid-column:span 2' in ';'.join(rules), rules
    # Only from the breakpoint: in one column a span would add a column.
    assert any(
        re.search(r'\.order-actions>:last-child:nth-child\(odd\)\{[^}]*grid-column:span 2', body)
        for prelude, body in _media_blocks(css) if 'min-width' in prelude
    )
    rules = re.findall(r'\.order-actions form>button\{([^}]*)\}', css)
    assert rules and 'width:100%' in ';'.join(rules), rules
