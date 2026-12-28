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
The event page in the shop's new look: the event's head (logo, name, date,
venue), one row per product with a stepper that starts at the basket's count,
one form that sets the basket (``event.cart.set``) and goes on to the checkout,
the voucher's pop-up and the organiser's text. Event series and seating plans
keep pretix's page.
"""
import datetime
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase
from django.utils.safestring import mark_safe
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import CartPosition, Item, Quota

from .test_event import EventTestMixin


class EventPageTest(EventTestMixin, TestCase):
    @scopes_disabled()
    def setUp(self):
        super().setUp()
        self.ticket = Item.objects.create(event=self.event, name='Early bird', default_price=Decimal('12.00'))
        self.quota = Quota.objects.create(event=self.event, name='Tickets', size=100)
        self.quota.items.add(self.ticket)

    @property
    def url(self):
        return '/%s/%s/' % (self.orga.slug, self.event.slug)

    def page(self):
        response = self.client.get(self.url)
        assert response.status_code == 200
        return BeautifulSoup(response.content, 'lxml')

    @scopes_disabled()
    def product(self, name, price='10.00', size=100, **kwargs):
        item = Item.objects.create(event=self.event, name=name, default_price=Decimal(price), **kwargs)
        Quota.objects.create(event=self.event, name=name, size=size).items.add(item)
        return item

    def row(self, doc, name):
        for ticket in doc.select('main article.ticket'):
            if ticket.select_one('.ticket-name').get_text(' ', strip=True).startswith(name):
                return ticket
        raise AssertionError('no row for %s' % name)

    def add_to_cart(self, data):
        self.client.post(self.url + 'cart/add', data, follow=True)

    def test_event_page_uses_new_frame(self):
        response = self.client.get(self.url)
        html = response.content.decode()
        assert 'data-frame="shop"' in html and 'bootstrap' not in html.lower()
        assert [t.name for t in response.templates][0] == 'pretixpresale/event/index.html'
        doc = BeautifulSoup(html, 'lxml')
        assert doc.select_one('main#content > header.event-head h1.event-name').text.strip() == '30C3'
        # The frame's header holds no second name or logo.
        assert doc.select_one('header.shop-header .shop-brand') is None

    def test_event_series_keeps_the_legacy_page(self):
        with scopes_disabled():
            self.event.has_subevents = True
            self.event.save()
            self.event.subevents.create(name='Day 1', active=True, date_from=now() + datetime.timedelta(days=3))
        response = self.client.get(self.url)
        assert response.status_code == 200
        assert 'pretixpresale/legacy/event_index.html' in [t.name for t in response.templates]
        assert 'data-frame="shop"' not in response.content.decode()

    def test_header_has_image_or_logo_name_date_tile_and_venue(self):
        with scopes_disabled():
            self.event.location = 'Winselingseweg 47, Nijmegen'
            self.event.save()
        head = self.page().select_one('header.event-head')
        assert head.select_one('img.event-logo') is None
        assert head.select_one('h1.event-name').text.strip() == '30C3'
        rows = head.select('.info-row')
        assert rows[0].select_one('.icon-tile i.fa-solid.fa-calendar-days[aria-hidden="true"]') is not None
        assert str(self.event.date_from.year) in rows[0].get_text()
        assert rows[1].select_one('.icon-tile i.fa-solid.fa-location-dot') is not None
        assert 'Winselingseweg 47, Nijmegen' in rows[1].get_text()

        logo = 'file://' + default_storage.save('pub/ccc/30c3/logo.png', ContentFile(b'not really a png'))
        self.event.settings.set('logo_image', logo)
        img = self.page().select_one('header.event-head img.event-logo')
        assert img is not None and img['alt'] == '30C3'

    def date_row(self):
        return self.page().select('header.event-head .info-row')[0]

    def set_dates(self, date_from, date_to=None):
        with scopes_disabled():
            self.event.date_from = date_from
            self.event.date_to = date_to
            self.event.save()

    def test_date_is_the_day_written_out_in_each_language(self):
        # A Sunday, in the event's time zone.
        self.set_dates(datetime.datetime(2032, 12, 26, 21, 0, tzinfo=datetime.timezone.utc))
        expected = {
            'en': 'Sunday, 26th December 2032',
            'nl': 'zondag 26 december 2032',
            'nl-informal': 'zondag 26 december 2032',
            'de': 'Sonntag, 26. Dezember 2032',
            'de-informal': 'Sonntag, 26. Dezember 2032',
        }
        for locale, text in expected.items():
            self.event.settings.locales = [locale]
            self.event.settings.locale = locale
            day = self.date_row().select_one('time.event-day')
            assert day is not None, locale
            assert (day.get_text(strip=True), day['datetime']) == (text, '2032-12-26'), locale

    def test_times_go_on_the_line_under_the_day(self):
        start = datetime.datetime(2032, 12, 26, 21, 0, tzinfo=datetime.timezone.utc)
        self.set_dates(start, start + datetime.timedelta(hours=6))
        row = self.date_row()
        lines = row.select_one('time.event-day').find_parent('div').find_next_siblings('div')
        assert lines[0].get_text(' ', strip=True) == '21:00 – 03:00'
        assert row.get_text().count('2032') == 1

    def test_without_the_end_the_line_has_the_start_only(self):
        start = datetime.datetime(2032, 12, 26, 21, 0, tzinfo=datetime.timezone.utc)
        self.set_dates(start, start + datetime.timedelta(hours=6))
        self.event.settings.show_date_to = False
        row = self.date_row()
        assert row.select_one('time.event-day').get_text(strip=True) == 'Sunday, 26th December 2032'
        assert '03:00' not in row.get_text()
        self.event.settings.show_times = False
        assert '21:00' not in self.date_row().get_text()

    def test_an_event_of_several_days_keeps_the_range(self):
        start = datetime.datetime(2032, 12, 24, 21, 0, tzinfo=datetime.timezone.utc)
        self.set_dates(start, start + datetime.timedelta(days=2))
        row = self.date_row()
        assert row.select_one('time.event-day') is None
        assert '24' in row.get_text() and '26' in row.get_text()

    def test_calendar_link_points_to_ical(self):
        link = self.page().select_one('header.event-head a.small-link')
        assert link['href'] == self.url + 'ical'
        assert link.text.strip() == 'Add to Calendar'

    def test_steppers_start_at_cart_contents(self):
        other = self.product('Late ticket')
        with scopes_disabled():
            self.event.vouchers.create(code='FRIEND', item=self.ticket)
        self.add_to_cart({'item_%d' % self.ticket.pk: '2'})
        # A position bought with a voucher is the voucher's, not the stepper's.
        self.add_to_cart({'item_%d' % self.ticket.pk: '1', '_voucher_code': 'FRIEND'})
        doc = self.page()
        field = self.row(doc, 'Early bird').select_one('.stepper input[name="item_%d"]' % self.ticket.pk)
        assert field['type'] == 'number' and field['value'] == '2' and field['min'] == '0'
        assert self.row(doc, 'Late ticket').select_one('input[name="item_%d"]' % other.pk)['value'] == '0'
        assert 'data-cart-empty' not in doc.select_one('form[data-asynctask]').attrs

    def test_stepper_max_follows_quota_and_order_limits(self):
        # The stepper's max is what the buyer may hold: what is left plus what
        # the basket already holds, never more than one order allows.
        few = self.product('Few left', size=3)
        capped = self.product('Capped', max_per_order=4)
        self.add_to_cart({'item_%d' % few.pk: '2'})
        doc = self.page()
        assert self.row(doc, 'Few left').select_one('.stepper input')['max'] == '3'
        assert self.row(doc, 'Capped').select_one('.stepper input[name="item_%d"]' % capped.pk)['max'] == '4'
        assert self.row(doc, 'Early bird').select_one('.stepper input')['max'] == '10'

    def test_sold_out_row_the_basket_holds_stays_changeable(self):
        # The basket's own lines sold the quota out: the buyer can still lower
        # them, but not raise them, and no "left" badge shows.
        held = self.product('Last two', size=2)
        self.event.settings.set('show_quota_left', True)
        self.add_to_cart({'item_%d' % held.pk: '2'})
        row = self.row(self.page(), 'Last two')
        assert 'is-out' not in row['class'] and row.select_one('.ticket-state') is None
        field = row.select_one('.stepper input[name="item_%d"]' % held.pk)
        assert field['value'] == '2' and field['max'] == '2'
        assert row.select_one('.badge') is None

    def test_the_stepper_knows_the_minimum_per_order(self):
        field = self.page().select_one('#item_%d' % self.ticket.pk)
        assert not field.has_attr('data-least')
        self.ticket.min_per_order = 2
        self.ticket.save()
        field = self.page().select_one('#item_%d' % self.ticket.pk)
        assert (field['data-least'], field['data-product']) == ('2', str(self.ticket.pk))
        # On a voucher's page too, which a personal link opens.
        with scopes_disabled():
            self.event.vouchers.create(code='FRIEND', item=self.ticket, max_usages=4)
        doc = BeautifulSoup(self.client.get(self.url + 'redeem?voucher=FRIEND').content, 'lxml')
        assert doc.select_one('#item_%d' % self.ticket.pk)['data-least'] == '2'

    def test_sold_out_variation_links_its_waiting_list(self):
        with scopes_disabled():
            shirt = Item.objects.create(event=self.event, name='Shirt', default_price=Decimal('20.00'))
            large = shirt.variations.create(value='Large')
            gone = Quota.objects.create(event=self.event, name='Shirts', size=0)
            gone.items.add(shirt)
            gone.variations.add(large)
        self.event.settings.set('waiting_list_enabled', True)
        doc = self.page()
        row = self.row(doc, 'Shirt')
        # A waiting list instead of the sold-out words: a button, and the row
        # is not dimmed. A paid product keeps its price.
        link = row.select_one('a.btn-outline.ticket-line')
        assert link['href'] == self.url + 'waitinglist?item=%d&var=%d' % (shirt.pk, large.pk)
        assert link.get_text(' ', strip=True) == 'Add me to the waiting list'
        assert row.select_one('.ticket-state') is None
        assert 'is-out' not in row['class']
        assert '20.00' in row.select_one('.ticket-price').get_text()
        assert self.row(doc, 'Early bird').select_one('a.ticket-line') is None

    def test_free_waiting_list_row_shows_no_price(self):
        signup = self.product('Pre-registration', price='0.00', size=0)
        self.event.settings.set('waiting_list_enabled', True)
        row = self.row(self.page(), 'Pre-registration')
        assert row.select_one('.ticket-price') is None
        assert row.select_one('.ticket-state') is None
        link = row.select_one('a.btn-outline.ticket-line')
        assert link['href'] == self.url + 'waitinglist?item=%d' % signup.pk

    def test_basket_shows_while_it_holds_tickets(self):
        # The basket is in the header and its pop-up, outside the page's
        # form; pretix's basket box is gone.
        assert self.page().select_one('dialog#cart-dialog') is None
        self.add_to_cart({'item_%d' % self.ticket.pk: '2'})
        doc = self.page()
        lines = doc.select('dialog#cart-dialog .basket-line')
        assert lines and 'Early bird' in lines[0].get_text()
        assert doc.select_one('form[data-asynctask] .basket') is None
        assert doc.select_one('.cart-row') is None

    def test_form_posts_to_cart_set_with_all_products(self):
        with scopes_disabled():
            shirt = Item.objects.create(event=self.event, name='Shirt', default_price=Decimal('20.00'))
            large = shirt.variations.create(value='Large')
            self.quota.items.add(shirt)
            self.quota.variations.add(large)
        doc = self.page()
        form = doc.select_one('main form[data-asynctask]')
        assert form['method'] == 'post'
        action = urlsplit(form['action'])
        assert action.path == self.url + 'cart/set'
        query = parse_qs(action.query)
        assert query['next'] == [self.url + 'checkout/start']
        assert query['next_error'] == [self.url]
        assert form.select_one('input[name="csrfmiddlewaretoken"]') is not None
        names = {i['name'] for i in form.select('.stepper input')}
        assert names == {'item_%d' % self.ticket.pk, 'variation_%d_%d' % (shirt.pk, large.pk)}
        assert self.row(doc, 'Shirt').select_one('.ticket-name').get_text(' ', strip=True) == 'Shirt · Large'
        button = form.select_one('button.btn-main[type="submit"]')
        assert button.get_text(' ', strip=True) == 'Proceed to checkout'
        assert 'data-cart-empty' in form.attrs

    def test_checkout_button_in_dutch(self):
        for locale in ('nl', 'nl-informal'):
            self.event.settings.locales = [locale]
            self.event.settings.locale = locale
            button = self.page().select_one('main form button.btn-main[type="submit"]')
            assert button.get_text(' ', strip=True) == 'Doorgaan naar afrekenen', locale

    def test_sold_out_and_available_from_states(self):
        self.product('Gone', size=0)
        self.product('Free gone', price='0.00', size=0)
        self.product('Later', available_from=now() + datetime.timedelta(days=2), available_from_mode='info')
        self.product('Over', available_until=now() - datetime.timedelta(days=2), available_until_mode='info')
        doc = self.page()
        for name, words in (('Gone', 'Sold out'), ('Free gone', 'Fully booked'),
                            ('Later', 'Not available yet.'), ('Over', 'Not available any more.')):
            row = self.row(doc, name)
            assert 'is-out' in row['class'], name
            assert row.select_one('.ticket-action .ticket-state').get_text(' ', strip=True) == words, name
            assert row.select_one('.stepper') is None, name
        assert 'is-out' not in self.row(doc, 'Early bird')['class']

    def test_all_sold_out_offers_the_waiting_list(self):
        # One button under the products, as in the mockup; with one product
        # to wait for, it goes straight to that product's sign-up. The row
        # says it is sold out, dimmed, without a button of its own.
        with scopes_disabled():
            self.quota.size = 0
            self.quota.save()
        self.event.settings.set('waiting_list_enabled', True)
        doc = self.page()
        assert doc.select_one('main button.btn-main') is None
        link = doc.select_one('main a.btn-main')
        assert link['href'] == self.url + 'waitinglist?item=%d' % self.ticket.pk
        assert link.select_one('i.fa-bell') is not None
        assert len(doc.select('main a[href*="waitinglist"]')) == 1
        row = self.row(doc, 'Early bird')
        assert 'is-out' in row['class']
        assert row.select_one('.ticket-state').get_text(' ', strip=True) == 'Sold out'

    def test_all_sold_out_with_several_waiting_lists_links_the_choice(self):
        with scopes_disabled():
            self.quota.size = 0
            self.quota.save()
        self.product('Late', size=0)
        self.event.settings.set('waiting_list_enabled', True)
        doc = self.page()
        assert [a['href'] for a in doc.select('main a[href*="waitinglist"]')] == [self.url + 'waitinglist']

    def test_one_sold_out_variation_links_its_waiting_list_from_the_page(self):
        with scopes_disabled():
            self.quota.items.remove(self.ticket)
            shirt = Item.objects.create(event=self.event, name='Shirt', default_price=Decimal('20.00'))
            large = shirt.variations.create(value='Large')
            gone = Quota.objects.create(event=self.event, name='Shirts', size=0)
            gone.items.add(shirt)
            gone.variations.add(large)
        self.event.settings.set('waiting_list_enabled', True)
        doc = self.page()
        assert [a['href'] for a in doc.select('main a[href*="waitinglist"]')] == [
            self.url + 'waitinglist?item=%d&var=%d' % (shirt.pk, large.pk)
        ]

    def test_a_free_sign_up_has_one_waiting_list_button(self):
        # The head start's placeholder: a free product to sign up for before
        # the sale. The page's button is the only one; the row shows no
        # "Fully booked" and is not dimmed (the mockup's page before the sale).
        with scopes_disabled():
            self.quota.items.remove(self.ticket)
        signup = self.product('Pre-registration', price='0.00', size=0)
        self.event.settings.set('waiting_list_enabled', True)
        doc = self.page()
        assert [a['href'] for a in doc.select('main a[href*="waitinglist"]')] == [
            self.url + 'waitinglist?item=%d' % signup.pk
        ]
        row = self.row(doc, 'Pre-registration')
        assert 'is-out' not in row['class']
        assert row.select_one('.ticket-state') is None and row.select_one('.ticket-price') is None

    def test_before_the_sale_there_is_no_main_button(self):
        with scopes_disabled():
            self.event.presale_start = now() + datetime.timedelta(days=3)
            self.event.save()
        doc = self.page()
        assert doc.select_one('main .alert-info') is not None
        assert doc.select_one('main .btn-main') is None

    def test_quota_left_badge_follows_pretix_rule(self):
        with scopes_disabled():
            self.quota.size = 4
            self.quota.save()
        self.product('Hidden count', size=4)
        self.event.settings.set('show_quota_left', False)
        with scopes_disabled():
            self.ticket.show_quota_left = True
            self.ticket.save()
        doc = self.page()
        badge = self.row(doc, 'Early bird').select_one('.ticket-name span.badge.badge-warn')
        assert badge.text.strip() == '4 left'
        assert self.row(doc, 'Hidden count').select_one('.badge') is None

    def test_free_price_product_has_amount_field(self):
        # The amount suggests nothing, not even the product's suggested price:
        # it starts empty, with the lowest price as its placeholder.
        gift = self.product('Support us', price='1.00', free_price=True, free_price_suggestion=Decimal('10.00'))
        row = self.row(self.page(), 'Support us')
        amount = row.select_one('label.amount input[name="price_%d"]' % gift.pk)
        assert amount['min'] == '1.00' and amount['inputmode'] == 'decimal'
        assert amount.get('value', '') == '' and amount['placeholder'] == '1.00'
        assert row.select_one('.stepper input[name="item_%d"]' % gift.pk) is not None

    def test_free_price_sold_once_is_an_amount_alone(self):
        # Without a stepper, nobody orders the lowest price by pressing +: the
        # field names no amount, and the row no price.
        gift = self.product('Support us', price='1.00', free_price=True, max_per_order=1)
        row = self.row(self.page(), 'Support us')
        amount = row.select_one('label.amount input[name="price_%d"]' % gift.pk)
        assert amount.has_attr('data-amount-only') and amount['min'] == '1.00'
        assert amount.get('value', '') == '' and amount['placeholder'] == 'Your amount'
        assert '1.00' in amount['data-message-min']
        assert row.select_one('input[name="_amount_only"]')['value'] == 'item_%d' % gift.pk
        assert row.select_one('.stepper') is None and row.select_one('.ticket-price strong') is None
        assert row.select_one('input[name="item_%d"]' % gift.pk) is None
        self.add_to_cart({'item_%d' % gift.pk: '1', 'price_%d' % gift.pk: '15.00'})
        assert self.row(self.page(), 'Support us').select_one('label.amount input')['value'] == '15.00'

    def test_free_price_sold_once_shows_a_line_without_an_amount(self):
        # A line put in the basket without an amount costs the lowest price; an
        # empty field would take it out with the next change.
        gift = self.product('Support us', price='1.00', free_price=True, max_per_order=1)
        self.add_to_cart({'item_%d' % gift.pk: '1'})
        assert self.row(self.page(), 'Support us').select_one('label.amount input')['value'] == '1.00'
        # Sent back, it is the same line; its own price shows, also when the
        # product's has changed since.
        with scopes_disabled():
            before = CartPosition.objects.get(item=gift).pk
        self.client.post(self.url + 'cart/set', {'_amount_only': 'item_%d' % gift.pk, 'price_%d' % gift.pk: '1.00'})
        with scopes_disabled():
            assert CartPosition.objects.get(item=gift).pk == before
            gift.default_price = Decimal('2.00')
            gift.save()
        assert self.row(self.page(), 'Support us').select_one('label.amount input')['value'] == '1.00'

    def test_free_price_sold_once_and_sold_out_keeps_its_price(self):
        self.product('Support us', price='1.00', free_price=True, max_per_order=1, size=0)
        row = self.row(self.page(), 'Support us')
        assert row.select_one('.ticket-price strong') is not None and row.select_one('.amount') is None

    def test_free_price_sold_once_keeps_its_stepper_with_a_voucher(self):
        gift = self.product('Support us', price='1.00', free_price=True, max_per_order=1)
        with scopes_disabled():
            self.event.vouchers.create(code='FRIEND', max_usages=5)
        page = BeautifulSoup(self.client.get(self.url + 'redeem?voucher=FRIEND').content, 'lxml')
        row = self.row(page, 'Support us')
        assert row.select_one('.stepper input[name="item_%d"]' % gift.pk) is not None
        assert row.select_one('[data-amount-only]') is None

    def test_free_price_amount_keeps_the_basket_amount(self):
        gift = self.product('Support us', price='1.00', free_price=True, free_price_suggestion=Decimal('10.00'))
        self.add_to_cart({'item_%d' % gift.pk: '1', 'price_%d' % gift.pk: '15.00'})
        amount = self.row(self.page(), 'Support us').select_one('label.amount input')
        assert amount['value'] == '15.00'

    def test_tax_note_follows_pretix(self):
        # With the included tax shown, as pretix's page: a gross price says
        # what it includes, a net price what comes on top.
        with scopes_disabled():
            vat = self.event.tax_rules.create(rate=Decimal('19.00'), name='VAT')
            self.ticket.tax_rule = vat
            self.ticket.save()
        self.event.settings.show_included_tax = True
        note = self.row(self.page(), 'Early bird').select_one('.ticket-price').get_text(' ', strip=True)
        assert 'incl. 19% VAT' in note
        self.event.settings.display_net_prices = True
        note = self.row(self.page(), 'Early bird').select_one('.ticket-price').get_text(' ', strip=True)
        assert 'plus 19% VAT' in note and 'incl.' not in note

    def test_included_tax_note_is_left_out_by_default(self):
        # What a gross price includes is left out unless the organiser shows
        # it; what a net price adds is always shown.
        with scopes_disabled():
            vat = self.event.tax_rules.create(rate=Decimal('19.00'), name='VAT')
            self.ticket.tax_rule = vat
            self.ticket.save()
        note = self.row(self.page(), 'Early bird').select_one('.ticket-price').get_text(' ', strip=True)
        assert 'VAT' not in note and 'incl.' not in note
        self.event.settings.display_net_prices = True
        note = self.row(self.page(), 'Early bird').select_one('.ticket-price').get_text(' ', strip=True)
        assert 'plus 19% VAT' in note

    def test_included_tax_setting_is_on_the_tax_settings_page(self):
        self.client.login(email='dummy@dummy.dummy', password='dummy')
        url = '/control/event/%s/%s/settings/tax/' % (self.orga.slug, self.event.slug)
        doc = BeautifulSoup(self.client.get(url).content, 'lxml')
        field = doc.select_one('input[name="show_included_tax"]')
        assert field is not None and field['type'] == 'checkbox' and not field.has_attr('checked')
        data = {'tax_rounding': 'line', 'display_net_prices': 'False', 'show_included_tax': 'on'}
        assert self.client.post(url, data).status_code == 302
        self.event.settings.flush()
        assert self.event.settings.show_included_tax is True

    def test_price_note_and_listing_override_render(self):
        with scopes_disabled():
            self.event.plugins = 'tests.testdummy'
            self.event.save()
        self.event.settings.set('testdummy_price_note', True)
        row = self.row(self.page(), 'Early bird')
        assert row.select_one('.ticket-price strong') is not None
        assert row.select_one('.ticket-price .note').text.strip() == 'Fee for Early bird'
        self.event.settings.set('testdummy_listing', True)
        row = self.row(self.page(), 'Early bird')
        assert row.select_one('.ticket-state').text.strip() == 'Soon'
        assert row.select_one('.stepper') is None
        assert row.select_one('.ticket-price strong') is None

    def test_code_dialog_links_to_redeem_page(self):
        assert self.page().select_one('[data-dialog="code-dialog"]') is None
        with scopes_disabled():
            self.event.vouchers.create(code='FRIEND')
        doc = self.page()
        chip = doc.select_one('main a.btn-chip[data-dialog="code-dialog"]')
        assert chip['href'] == self.url + 'redeem'
        dialog = doc.select_one('dialog.sheet#code-dialog')
        assert dialog.select_one('button.sheet-close[data-close]')['aria-label'] == 'Close'
        form = dialog.select_one('form')
        assert form['method'] == 'get' and form['action'] == self.url + 'redeem'
        assert form.select_one('input[name="voucher"]').has_attr('required')

    def test_front_page_text_under_about(self):
        assert self.page().select_one('section.prose-shop') is None
        self.event.settings.set('frontpage_text', 'A night on the river.')
        about = self.page().select_one('main section.prose-shop')
        assert about.select_one('h2').text.strip() == 'About the event'
        assert 'A night on the river.' in about.get_text()

    def test_front_page_top_and_bottom_signals_render(self):
        with scopes_disabled():
            self.event.plugins = 'tests.testdummy'
            self.event.save()
        self.event.settings.set('testdummy_front_page', True)
        main = str(self.page().select_one('main'))
        assert main.index('testdummy-front-top') < main.index('data-asynctask') < main.index('testdummy-front-bottom')

    def test_scripts_are_modules_and_no_inline_script(self):
        with scopes_disabled():
            self.event.vouchers.create(code='FRIEND')
        doc = self.page()
        modules = [s['src'] for s in doc.select('script[type="module"][src]')]
        for name in ('stepper', 'choose', 'dialog', 'asynctask'):
            assert any('pretixpresale/shop/js/%s.js' % name in m for m in modules), name
        data_blocks = ('application/ld+json', 'text/plain')
        assert [s for s in doc.select('script:not([src])') if s.get('type') not in data_blocks] == []
        assert doc.select('[style]') == []
        assert [t.name for t in doc.find_all(True) if any(a.startswith('on') for a in t.attrs)] == []


class FrontPageButtonsTest(EventTestMixin, TestCase):
    """The ``front_page_buttons`` hook: a plugin's buttons among the event
    page's chips, after "Voucher"; never inside the widget."""

    @scopes_disabled()
    def setUp(self):
        super().setUp()
        item = Item.objects.create(event=self.event, name='Early bird', default_price=Decimal('12.00'))
        Quota.objects.create(event=self.event, name='Tickets', size=100).items.add(item)
        self.calls = []

        def buttons(sender, request=None, subevent=None, **kwargs):
            self.calls.append((sender, request, subevent))
            return mark_safe('<a class="btn-chip hook-button" href="/elsewhere/">Elsewhere</a>')

        # A receiver of no plugin counts as pretix's own, so it is sent for any event.
        setattr(buttons, '__mocked_app', 'CORE')
        from pretix.presale.signals import front_page_buttons
        front_page_buttons.connect(buttons, dispatch_uid='test_front_page_buttons', weak=False)
        self.addCleanup(front_page_buttons.disconnect, dispatch_uid='test_front_page_buttons')

    def page(self, path=''):
        response = self.client.get('/%s/%s/%s' % (self.orga.slug, self.event.slug, path))
        assert response.status_code == 200
        return BeautifulSoup(response.content, 'lxml')

    def test_front_page_buttons_render_inside_the_chips(self):
        chips = self.page().select_one('main .chips')
        assert [a['class'] for a in chips.select('a')] == [['btn-chip', 'hook-button']]
        [(sender, request, subevent)] = self.calls
        assert sender == self.event and request is not None and subevent is None
        with scopes_disabled():
            self.event.vouchers.create(code='FRIEND')
        links = self.page().select('main .chips > a')
        assert links[0].get('data-dialog') == 'code-dialog'
        assert 'hook-button' in links[-1]['class'] and len(links) == 2

    def test_front_page_buttons_are_not_sent_in_the_widget(self):
        doc = self.page('w/aaaaaaaaaaaaaaaa/')
        assert self.calls == []
        assert doc.select_one('.hook-button') is None
        assert doc.select_one('.chips') is None


class EventPageChipsTest(EventTestMixin, TestCase):
    @scopes_disabled()
    def setUp(self):
        super().setUp()
        item = Item.objects.create(event=self.event, name='Early bird', default_price=Decimal('12.00'))
        Quota.objects.create(event=self.event, name='Tickets', size=100).items.add(item)

    def test_event_page_has_no_resend_button(self):
        # The resend page is reached through the order emails, or a footer link a plugin adds.
        with scopes_disabled():
            self.event.vouchers.create(code='FRIEND')
        response = self.client.get('/%s/%s/' % (self.orga.slug, self.event.slug))
        doc = BeautifulSoup(response.content, 'lxml')
        assert doc.select('main a[href$="/resend/"]') == []
        assert 'Resend order link' not in doc.get_text()
        assert [a.get('data-dialog') for a in doc.select('main .chips > a')] == ['code-dialog']

    def test_no_chips_without_vouchers_or_buttons(self):
        response = self.client.get('/%s/%s/' % (self.orga.slug, self.event.slug))
        assert BeautifulSoup(response.content, 'lxml').select_one('.chips') is None

    def test_chips_are_two_equal_columns_an_odd_last_one_spanning_the_row(self):
        import re

        from django.contrib.staticfiles import finders

        with open(finders.find('pretixpresale/shop/shop.build.css')) as f:
            css = f.read()
        rules = ';'.join(re.findall(r'(?<![\w-])\.chips\{([^}]*)\}', css))
        assert 'display:grid' in rules and 'grid-template-columns:repeat(2,minmax(0,1fr))' in rules, rules
        rules = ';'.join(re.findall(r'\.chips>\.btn-chip:last-child:nth-child\(odd\)\{([^}]*)\}', css))
        assert 'grid-column:1/-1' in rules, rules
        # The label left, the chevron right.
        rules = ';'.join(re.findall(r'\.chips>\.btn-chip::?after\{([^}]*)\}', css))
        assert 'margin-left:auto' in rules, rules
