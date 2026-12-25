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
The other pages a buyer reaches, in the shop's new look: the voucher's page
(a row per product it allows, setting the basket with the voucher), the
waiting list and leaving it, the organiser's front page with its events as
cards, the accessibility text, the notice that cookies are blocked, the
offline shop and the page shown while a request is being processed.
"""
import datetime
from datetime import timedelta
from decimal import Decimal
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from django.test import TestCase, override_settings
from django.utils.timezone import now
from django_scopes import scopes_disabled
from tests.presale.test_cart import CartTestMixin

from pretix.base.models import (
    CartPosition, Event, Item, Quota, WaitingListEntry,
)

from .test_event import EventTestMixin
from .test_redesign_frames import LEGACY, REDESIGNED


def soup(response):
    return BeautifulSoup(response.content.decode(), 'lxml')


def assert_new_frame(doc):
    assert doc.select_one('html')['data-frame'] == 'shop'


def inline_scripts(doc):
    """Scripts a browser would run: no src, and no data type (JSON, or the frame's text/plain values)."""
    return [s for s in doc.select('script') if not s.get('src')
            and s.get('type') not in ('application/json', 'application/ld+json', 'text/plain')]


class VoucherPageTest(CartTestMixin, TestCase):
    def base(self):
        return '/%s/%s/' % (self.orga.slug, self.event.slug)

    def position(self, voucher=None):
        with scopes_disabled():
            return CartPosition.objects.create(
                event=self.event, cart_id=self.session_key, item=self.ticket, price=23,
                expires=now() + timedelta(minutes=10), voucher=voucher,
            )

    def test_voucher_page_posts_set_with_voucher_and_starts_at_its_lines(self):
        with scopes_disabled():
            voucher = self.event.vouchers.create(code='HEADSTART', max_usages=5, item=self.ticket)
        self.position()
        self.position(voucher)
        self.position(voucher)

        response = self.client.get(self.base() + 'redeem?voucher=HEADSTART')
        assert response.status_code == 200
        doc = soup(response)
        assert_new_frame(doc)

        form = doc.select_one('main form[method=post]')
        action = urlsplit(form['action'])
        assert action.path == self.base() + 'cart/set'
        assert parse_qs(action.query)['next'] == [self.base() + 'checkout/start']
        assert form.has_attr('data-live-basket')
        assert form.select_one('input[name=_voucher_code]')['value'] == 'HEADSTART'

        # One row: the voucher allows the ticket only. Its stepper counts the
        # two lines with the voucher, not the one without.
        rows = form.select('article.ticket')
        assert len(rows) == 1
        assert 'Early-bird ticket' in rows[0].get_text()
        assert rows[0].select_one('input[name=item_%d]' % self.ticket.pk)['value'] == '2'
        assert form.select_one('button#btn-add-to-cart[type=submit]')

    def test_single_use_voucher_page_offers_a_choice_of_one(self):
        # A voucher with one use left buys one product, so the rows are a
        # choice, as on pretix's page: a radio per row, named _selected_item,
        # with a zero for every row so that setting the basket drops the others.
        # One row is chosen already, as pretix does.
        with scopes_disabled():
            self.event.vouchers.create(code='SOLO', max_usages=1)
            self.event.vouchers.create(code='ONLYTICKET', max_usages=1, item=self.ticket)

        doc = soup(self.client.get(self.base() + 'redeem?voucher=SOLO'))
        form = doc.select_one('main form[method=post]')
        rows = form.select('article.ticket')
        fields = {'item_%d' % self.ticket.pk, 'variation_%d_%d' % (self.shirt.pk, self.shirt_red.pk),
                  'variation_%d_%d' % (self.shirt.pk, self.shirt_blue.pk)}
        assert {r.select_one('input[type=radio]')['value'] for r in rows} == fields
        for row in rows:
            choice = row.select_one('input[type=radio]')
            assert choice['name'] == '_selected_item'
            assert row.select_one('input[type=hidden][name="%s"]' % choice['value'])['value'] == '0'
            assert not row.select_one('.stepper')
            assert not choice.has_attr('checked')

        doc = soup(self.client.get(self.base() + 'redeem?voucher=ONLYTICKET'))
        choices = doc.select('main form[method=post] input[name=_selected_item]')
        assert [c['value'] for c in choices] == ['item_%d' % self.ticket.pk]
        # Nothing to choose, so no button that does nothing.
        assert choices[0]['type'] == 'hidden'

        # Nor beside products that are sold out.
        with scopes_disabled():
            Quota.objects.filter(pk=self.quota_shirts.pk).update(size=0)
        doc = soup(self.client.get(self.base() + 'redeem?voucher=SOLO'))
        choices = doc.select('main form[method=post] input[name=_selected_item]')
        assert [(c['value'], c['type']) for c in choices] == [('item_%d' % self.ticket.pk, 'hidden')]

    def test_single_use_voucher_choice_replaces_its_line(self):
        with scopes_disabled():
            voucher = self.event.vouchers.create(code='SOLO', max_usages=1)
        self.position(voucher)
        red = 'variation_%d_%d' % (self.shirt.pk, self.shirt_red.pk)
        self.client.post(self.base() + 'cart/set', {
            '_voucher_code': 'SOLO',
            'item_%d' % self.ticket.pk: '0',
            red: '0',
            'variation_%d_%d' % (self.shirt.pk, self.shirt_blue.pk): '0',
            '_selected_item': red,
        })
        with scopes_disabled():
            lines = list(CartPosition.objects.filter(cart_id=self.session_key, event=self.event))
        assert [(p.item_id, p.variation_id, p.voucher_id) for p in lines] == [
            (self.shirt.pk, self.shirt_red.pk, voucher.pk)
        ]

    def test_voucher_form_page_new_frame(self):
        response = self.client.get(self.base() + 'redeem')
        assert response.status_code == 200
        doc = soup(response)
        assert_new_frame(doc)
        form = doc.select_one('main form[method=get]')
        assert form['action'] == self.base() + 'redeem'
        assert form.select_one('input[name=voucher][required]')


class OtherPagesTest(EventTestMixin, TestCase):
    @scopes_disabled()
    def setUp(self):
        super().setUp()
        self.event.settings.set('waiting_list_enabled', True)
        self.ticket = Item.objects.create(event=self.event, name='Early-bird ticket', default_price=Decimal('12.00'))
        Quota.objects.create(event=self.event, name='Tickets', size=100).items.add(self.ticket)
        self.sold_out = Item.objects.create(event=self.event, name='Late ticket', default_price=Decimal('15.00'))
        Quota.objects.create(event=self.event, name='Gone', size=0).items.add(self.sold_out)

    def base(self):
        return '/%s/%s/' % (self.orga.slug, self.event.slug)

    def page(self, url, status=200):
        response = self.client.get(url)
        assert response.status_code == status, url
        return soup(response)

    def test_waitinglist_page_shows_only_info_lines(self):
        # pretix's explanation is gone; a plugin's waitinglist_info lines
        # stay, and the button points to them.
        doc = self.page(self.base() + 'waitinglist/?item=%d' % self.sold_out.pk)
        assert_new_frame(doc)
        form = doc.select_one('main form[method=post]')
        assert form.select_one('input[name=email]')
        button = form.select_one('button.btn-main[type=submit]')
        assert not button.has_attr('aria-describedby')
        assert doc.select_one('#add-to-list-description') is None
        assert 'If tickets become available again' not in doc.select_one('main').get_text()

        self.event.plugins = 'tests.testdummy'
        self.event.save()
        self.event.settings.set('testdummy_waitinglist_info', True)
        doc = self.page(self.base() + 'waitinglist/?item=%d' % self.sold_out.pk)
        main = doc.select_one('main')
        assert 'Waiting for Late ticket' in main.get_text()
        assert main.select_one('button.btn-main')['aria-describedby'] == 'add-to-list-description'

    def test_waitinglist_single_product_is_a_hidden_field(self):
        # One product to wait for, whatever the address asks: no select, the
        # product's name above the form.
        for url in ('waitinglist/?item=%d' % self.sold_out.pk, 'waitinglist/'):
            doc = self.page(self.base() + url)
            form = doc.select_one('main form[method=post]')
            assert form.select_one('select[name=itemvar]') is None
            field = form.select_one('input[type=hidden][name=itemvar]')
            assert field['value'] == str(self.sold_out.pk), url
            assert doc.select_one('main .panel-title').get_text(strip=True) == 'Late ticket'

    def test_waitinglist_several_products_offer_a_choice(self):
        with scopes_disabled():
            other = Item.objects.create(event=self.event, name='Door ticket', default_price=Decimal('20.00'))
            Quota.objects.create(event=self.event, name='Door', size=0).items.add(other)
        doc = self.page(self.base() + 'waitinglist/?item=%d' % self.sold_out.pk)
        select = doc.select_one('main form select[name=itemvar]')
        values = {o['value'] for o in select.select('option') if o['value']}
        assert values == {str(self.sold_out.pk), str(other.pk)}
        assert doc.select_one('main .panel-title') is None

    def test_waitinglist_sign_up_promises_an_email_once_one_can_order(self):
        # The list also takes sign-ups before the sale opens: the message
        # promises an email once ordering is possible, not "available again".
        email = 'wait@example.org'
        for locale, expected in (
            ('en', "We've added you to the waiting list. We will send an email to %s "
                   "as soon as you can order." % email),
            ('nl', "We hebben u toegevoegd aan de wachtlijst. Zodra u kunt bestellen, "
                   "sturen we een e-mail naar %s." % email),
            ('nl-informal', "We hebben je toegevoegd aan de wachtlijst. Zodra je kunt bestellen, "
                            "sturen we een e-mail naar %s." % email),
        ):
            with scopes_disabled():
                WaitingListEntry.objects.filter(event=self.event).delete()
            self.event.settings.locales = [locale]
            self.event.settings.locale = locale
            response = self.client.post(
                self.base() + 'waitinglist/?item=%d' % self.sold_out.pk,
                {'email': email, 'itemvar': str(self.sold_out.pk)}, follow=True,
            )
            assert response.status_code == 200, locale
            assert [str(m) for m in response.context['messages']] == [expected], locale

    def test_waitinglist_remove_page_new_frame(self):
        with scopes_disabled():
            voucher = self.event.vouchers.create(code='SPOTFREE', item=self.sold_out)
            WaitingListEntry.objects.create(
                event=self.event, item=self.sold_out, email='buyer@example.org', voucher=voucher
            )
        doc = self.page(self.base() + 'waitinglist/remove?voucher=SPOTFREE')
        assert_new_frame(doc)
        form = doc.select_one('main form[method=post]')
        assert form.select_one('button.btn-main.btn-danger[type=submit]')
        assert 'selected from our waiting list' in doc.select_one('main').get_text()

    @scopes_disabled()
    def test_organizer_front_page_cards_and_past_events(self):
        past = Event.objects.create(
            organizer=self.orga, name='29C3', slug='29c3', live=True,
            date_from=datetime.datetime(now().year - 1, 12, 27, 14, 0, tzinfo=datetime.timezone.utc),
        )
        doc = self.page('/%s/' % self.orga.slug)
        assert_new_frame(doc)
        cards = doc.select('main article.event-card')
        assert len(cards) == 1
        link = cards[0].select_one('.event-card-name a')
        assert link.get_text(strip=True) == '30C3'
        assert link['href'] == self.base()
        assert str(self.event.date_from.year) in cards[0].select_one('.event-card-date').get_text()
        assert cards[0].select_one('.status').get_text(strip=True) == 'Buy now'

        more = doc.select_one('main a[href="?old=1"]')
        assert more.get_text(strip=True) == 'Show past events'
        doc = self.page('/%s/?old=1' % self.orga.slug)
        cards = doc.select('main article.event-card')
        assert [c.select_one('.event-card-name a').get_text(strip=True) for c in cards] == [str(past.name)]

    def test_accessibility_page_new_frame(self):
        self.orga.settings.set('accessibility_url', '')
        self.orga.settings.set('accessibility_text', 'Step-free access at the side door.')
        doc = self.page('/%s/accessibility' % self.orga.slug)
        assert_new_frame(doc)
        assert 'Step-free access' in doc.select_one('main .prose-shop').get_text()

    def test_cookie_notice_new_frame_without_scripts(self):
        # A fresh client has no session cookie: pretix's check finds cookies blocked.
        doc = self.page(self.base() + '?require_cookie=true')
        assert_new_frame(doc)
        main = doc.select_one('main')
        assert 'Cookies not supported' in main.get_text()
        retry = main.select_one('a.btn-main')
        assert retry['href'] == '?'
        assert not inline_scripts(doc)

    def test_offline_shop_page_new_frame(self):
        self.event.live = False
        self.event.save()
        doc = self.page(self.base(), status=403)
        assert_new_frame(doc)
        main = doc.select_one('main')
        assert 'Shop offline' in main.get_text()
        assert main.select_one('a[href="%s"]' % self.base())
        # The team's notice and its link belong to the shop that is live to the team only.
        assert 'Take it live now' not in doc.get_text()
        assert not inline_scripts(doc)
        # A shop that is not live tells the public nothing about its event, as
        # pretix's page did: neither the name nor the logo.
        assert '30C3' not in doc.get_text()
        assert not doc.select('.shop-brand, .shop-logo')

    @override_settings(HAS_CELERY=True)
    def test_async_waiting_page_new_frame_refreshes_without_scripts(self):
        result = mock.Mock(state='PROGRESS', info={'value': 40, 'steps': [{'label': 'Reserving', 'done': True}]})
        result.ready.return_value = False
        with mock.patch('pretix.base.views.tasks.get_task_result', return_value=result):
            response = self.client.get(self.base() + 'cart/set?async_id=abc-123')
        assert response.status_code == 200
        doc = soup(response)
        assert_new_frame(doc)
        assert doc.select_one('meta[http-equiv=refresh]')['content'] == '10'
        main = doc.select_one('main')
        assert main.select_one('progress')['value'] == '40'
        assert 'Reserving' in main.get_text()
        assert not doc.select('script[src*=jquery]')

    @override_settings(HAS_CELERY=True)
    def test_async_waiting_page_in_the_admin_keeps_pretix_look(self):
        self.client.login(email='dummy@dummy.dummy', password='dummy')
        result = mock.Mock(state='PROGRESS', info={'value': 40})
        result.ready.return_value = False
        with mock.patch('pretix.base.views.tasks.get_task_result', return_value=result):
            response = self.client.get('/control/event/%s/%s/vouchers/bulk_add?async_id=abc-123' % (
                self.orga.slug, self.event.slug))
        assert response.status_code == 200
        doc = soup(response)
        assert doc.select_one('html').get('data-frame') is None
        assert doc.select_one('meta[http-equiv=refresh]')['content'] == '10'


# The pages that keep pretix's frame, each a non-goal of the redesign.
NON_GOAL = {
    # Payment providers' own pages, for providers the shop does not offer
    "pretixplugins/paypal2/pay.html": "payment provider",
    "pretixplugins/stripe/sca.html": "payment provider",
    "pretixplugins/stripe/sca_return.html": "payment provider",
    "pretixpresale/event/checkout_addons.html": "add-ons",
    "pretixpresale/event/checkout_customer.html": "customer accounts",
    "pretixpresale/event/checkout_membership.html": "memberships",
    # Changing products after ordering: kept in Task 11 with the owner's approval
    "pretixpresale/event/order_change.html": "changing products",
    "pretixpresale/event/order_change_confirm.html": "changing products",
    "pretixpresale/event/position_change.html": "changing products",
    "pretixpresale/event/position_change_confirm.html": "changing products",
    "pretixpresale/event/order_giftcard.html": "gift cards",
    "pretixpresale/event/position_giftcard.html": "gift cards",
    "pretixpresale/event/timemachine.html": "the team's time machine",
    "pretixpresale/legacy/checkout_base.html": "add-ons, customer accounts and memberships",
    "pretixpresale/legacy/event_index.html": "event series and seating plans",
    "pretixpresale/organizers/calendar.html": "calendars",
    "pretixpresale/organizers/calendar_day.html": "calendars",
    "pretixpresale/organizers/calendar_week.html": "calendars",
    "pretixpresale/organizers/customer_address_delete.html": "customer accounts",
    "pretixpresale/organizers/customer_addresses.html": "customer accounts",
    "pretixpresale/organizers/customer_base.html": "customer accounts",
    "pretixpresale/organizers/customer_giftcards.html": "customer accounts",
    "pretixpresale/organizers/customer_info.html": "customer accounts",
    "pretixpresale/organizers/customer_login.html": "customer accounts",
    "pretixpresale/organizers/customer_membership.html": "customer accounts",
    "pretixpresale/organizers/customer_memberships.html": "customer accounts",
    "pretixpresale/organizers/customer_orders.html": "customer accounts",
    "pretixpresale/organizers/customer_password.html": "customer accounts",
    "pretixpresale/organizers/customer_profile_delete.html": "customer accounts",
    "pretixpresale/organizers/customer_profiles.html": "customer accounts",
    "pretixpresale/organizers/customer_registration.html": "customer accounts",
    "pretixpresale/organizers/customer_resetpw.html": "customer accounts",
    "pretixpresale/organizers/customer_setpassword.html": "customer accounts",
}


def test_legacy_list_holds_only_non_goal_pages():
    assert LEGACY == set(NON_GOAL), (
        f"legacy but not a non-goal: {sorted(LEGACY - set(NON_GOAL))}, "
        f"non-goal not listed: {sorted(set(NON_GOAL) - LEGACY)}"
    )
    assert {
        "pretixpresale/event/voucher.html",
        "pretixpresale/event/voucher_form.html",
        "pretixpresale/event/waitinglist.html",
        "pretixpresale/event/waitinglist_remove.html",
        "pretixpresale/event/cookies.html",
        "pretixpresale/event/offline.html",
        "pretixpresale/waiting.html",
        "pretixpresale/organizers/index.html",
        "pretixpresale/organizers/accessibility.html",
    } <= REDESIGNED
