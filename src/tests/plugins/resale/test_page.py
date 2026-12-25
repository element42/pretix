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
# warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU Affero General Public License for more
# details.
#
# You should have received a copy of the GNU Affero General Public License along with this program.  If not, see
"""The resale page and its cart: what it lists, how a ticket gets into a
resale cart, and how it keeps the shop's own products and carts apart."""
import contextlib
import json
from datetime import timedelta
from decimal import Decimal
from unittest import mock

import pytest
from bs4 import BeautifulSoup
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import (
    CartPosition, Event, Order, OrderPosition, Organizer,
)
from pretix.base.models.orders import CheckoutSession, OrderFee
from pretix.multidomain.urlreverse import eventreverse
from pretix.plugins.resale.channels import ensure_channel
from pretix.plugins.resale.models import ResaleAlert, ResaleOffer
from pretix.plugins.resale.services.offers import offer

PLUGINS = 'pretix.plugins.resale,pretix.plugins.banktransfer'
PAGE = '/dummy/dummy/resale/'
ADD = '/dummy/dummy/resale/add/'
NOTICE = 'Adding a resale ticket replaces the tickets in your cart.'
CLOSED = 'Resale is closed.'


@pytest.fixture(autouse=True)
def no_scope():
    with scopes_disabled():
        yield


@pytest.fixture
def organizer():
    return Organizer.objects.create(name='Dummy', slug='dummy', plugins='pretix.plugins.banktransfer')


@pytest.fixture
def event(organizer):
    event = Event.objects.create(
        organizer=organizer, name='Dummy', slug='dummy', live=True, plugins=PLUGINS,
        date_from=now() + timedelta(days=30), presale_start=now() - timedelta(days=1),
    )
    ensure_channel(organizer)
    event.settings.set('timezone', 'UTC')
    event.settings.set('attendee_names_asked', False)
    event.settings.set('payment_banktransfer__enabled', True)
    event.settings.set('payment_banktransfer__restrict_to_sales_channels', ['web', 'resale'])
    event.settings.resale_enabled = True
    return event


@pytest.fixture
def ticket(event):
    item = event.items.create(name='Beats only', default_price=Decimal('19.50'), admission=True)
    event.quotas.create(name='Shop', size=10).items.add(item)
    return item


@pytest.fixture
def resale_item(event, ticket):
    """Sold in the resale channel only, with a quota of its own."""
    channel = event.organizer.sales_channels.get(identifier='resale')
    item = event.items.create(name='Beats only (resale)', default_price=Decimal('19.50'), admission=True,
                              all_sales_channels=False)
    item.limit_sales_channels.add(channel)
    event.quotas.create(name='Resale', size=0).items.add(item)
    event.settings.resale_map = json.dumps({str(ticket.pk): item.pk})
    return item


def make_offers(event, ticket, count, code='SELL'):
    """`count` paid tickets of sellers, each offered for resale."""
    for n in range(count):
        order = Order.objects.create(
            code='%s%d' % (code, n), event=event, email='seller@example.org', status=Order.STATUS_PAID,
            datetime=now(), expires=now() + timedelta(days=10), total=Decimal('19.50'), locale='en',
            sales_channel=event.organizer.sales_channels.get(identifier='web'),
        )
        offer(OrderPosition.objects.create(order=order, item=ticket, price=Decimal('19.50')))


def buy(item, count=1):
    """The page's form: the count of one product."""
    return {'item_%d' % item.pk: str(count)}


def soup(response):
    return BeautifulSoup(response.content, 'lxml')


def text(response):
    return soup(response).get_text(' ', strip=True)


def current_cart(client, event):
    cart_id = client.session.get('current_cart_event_{}'.format(event.pk))
    return cart_id, (client.session['carts'][cart_id] if cart_id else None)


@pytest.mark.django_db
def test_page_lists_resale_products_with_free_count(client, event, ticket, resale_item):
    make_offers(event, ticket, 2)
    r = client.get(PAGE)
    assert r.status_code == 200
    rows = soup(r).select('.ticket')
    assert len(rows) == 1
    assert 'Beats only (resale)' in rows[0].select_one('.ticket-name').get_text()
    assert '€19.50' in rows[0].select_one('.ticket-price').get_text()
    stepper = rows[0].select_one('.stepper input[type=number]')
    assert stepper['name'] == 'item_%d' % resale_item.pk
    assert stepper['max'] == '2'
    assert soup(r).select_one('form[method=post] button[type=submit]').get_text(strip=True) == 'Proceed to checkout'
    assert rows[0].select('.badge') == []
    assert rows[0].select('button') == []
    assert CLOSED not in text(r)


@pytest.mark.django_db
def test_free_count_leaves_out_places_held_by_carts(client, event, ticket, resale_item):
    make_offers(event, ticket, 2)
    CartPosition.objects.create(
        event=event, cart_id='other', item=resale_item, price=Decimal('19.50'), expires=now() + timedelta(minutes=10),
    )
    assert soup(client.get(PAGE)).select_one('.stepper input')['max'] == '1'


@pytest.mark.django_db
def test_shop_index_never_lists_resale_products(client, event, ticket, resale_item):
    make_offers(event, ticket, 1)
    r = client.get('/dummy/dummy/')
    assert r.status_code == 200
    assert 'Beats only (resale)' not in text(r)
    assert 'Beats only' in text(r)


@pytest.mark.django_db
def test_event_page_links_to_the_resale_page_while_resale_is_open(client, event, ticket, resale_item):
    link = soup(client.get('/dummy/dummy/')).select_one('a[href="%s"]' % PAGE)
    assert link is not None
    event.settings.resale_enabled = False
    assert soup(client.get('/dummy/dummy/')).select_one('a[href="%s"]' % PAGE) is None
    event.settings.resale_enabled = True
    event.settings.resale_ends = now() - timedelta(minutes=1)
    assert soup(client.get('/dummy/dummy/')).select_one('a[href="%s"]' % PAGE) is None


@pytest.mark.django_db
def test_event_page_has_no_link_without_a_resale_product(client, event, ticket):
    assert soup(client.get('/dummy/dummy/')).select_one('a[href="%s"]' % PAGE) is None


@pytest.mark.django_db
def test_add_to_cart_starts_a_resale_cart_and_reaches_checkout(client, event, ticket, resale_item):
    make_offers(event, ticket, 2)
    r = client.post(ADD, buy(resale_item))
    assert r.status_code == 302
    assert r['Location'].endswith('/dummy/dummy/checkout/start')
    cart_id, cart = current_cart(client, event)
    assert cart['sales_channel'] == 'resale'
    positions = CartPosition.objects.filter(cart_id=cart_id)
    assert [(p.item_id, p.price) for p in positions] == [(resale_item.pk, Decimal('19.50'))]
    r = client.get(r['Location'], follow=True)
    assert r.status_code == 200
    assert r.wsgi_request.sales_channel.identifier == 'resale'
    assert soup(client.get(PAGE)).select_one('.stepper input')['max'] == '1'


@pytest.mark.django_db
def test_add_to_cart_takes_only_the_listed_resale_products(client, event, ticket, resale_item):
    make_offers(event, ticket, 2)
    client.post(ADD, {**buy(resale_item), 'item_%d' % ticket.pk: '3'})
    client.post(ADD, {'item_%d' % ticket.pk: '1'})
    assert list(CartPosition.objects.values_list('item_id', flat=True)) == [resale_item.pk]


@pytest.mark.django_db
def test_viewing_resale_page_keeps_the_web_cart(client, event, ticket, resale_item):
    make_offers(event, ticket, 1)
    client.post('/dummy/dummy/cart/add', {'item_%d' % ticket.pk: '1'}, follow=True)
    cart_id, cart = current_cart(client, event)
    assert CartPosition.objects.filter(cart_id=cart_id).count() == 1
    assert client.get(PAGE).status_code == 200
    assert current_cart(client, event)[0] == cart_id
    assert 'sales_channel' not in current_cart(client, event)[1]
    assert CartPosition.objects.filter(cart_id=cart_id, item=ticket).count() == 1


@pytest.mark.django_db
def test_notice_when_web_cart_would_be_replaced(client, event, ticket, resale_item):
    make_offers(event, ticket, 1)
    assert NOTICE not in text(client.get(PAGE))
    client.post('/dummy/dummy/cart/add', {'item_%d' % ticket.pk: '1'}, follow=True)
    assert NOTICE in text(client.get(PAGE))
    # Adding the resale ticket replaces them.
    web_cart = current_cart(client, event)[0]
    client.post(ADD, buy(resale_item))
    assert not CartPosition.objects.filter(cart_id=web_cart).exists()
    assert NOTICE not in text(client.get(PAGE))


@pytest.mark.django_db
def test_closed_outside_the_window(client, event, ticket, resale_item):
    make_offers(event, ticket, 1)
    event.settings.resale_ends = now() - timedelta(minutes=1)
    r = client.get(PAGE)
    assert r.status_code == 200
    assert CLOSED in text(r)
    assert soup(r).select('.ticket') == []
    assert soup(r).select('form[method=post]') == []
    r = client.post(ADD, buy(resale_item))
    assert r.status_code == 302
    assert not CartPosition.objects.exists()
    event.settings.resale_ends = now() + timedelta(days=1)
    event.settings.resale_starts = now() + timedelta(hours=1)
    assert CLOSED in text(client.get(PAGE))


@pytest.mark.django_db
def test_closed_while_resale_is_off(client, event, ticket, resale_item):
    make_offers(event, ticket, 1)
    event.settings.resale_enabled = False
    r = client.get(PAGE)
    assert r.status_code == 200
    assert CLOSED in text(r)
    assert soup(r).select('.ticket') == []
    client.post(ADD, buy(resale_item))
    assert not CartPosition.objects.exists()


@pytest.mark.django_db
def test_nothing_to_add_when_no_offer_is_free(client, event, ticket, resale_item):
    client.post('/dummy/dummy/cart/add', {'item_%d' % ticket.pk: '1'}, follow=True)
    web_cart = current_cart(client, event)[0]
    r = client.get(PAGE)
    assert r.status_code == 200
    rows = soup(r).select('.ticket')
    assert len(rows) == 1
    assert 'Sold out' in rows[0].get_text()
    assert rows[0].select('button') == []
    r = client.post(ADD, buy(resale_item), follow=True)
    assert r.status_code == 200
    # The web cart stays, and no resale cart came of it.
    assert current_cart(client, event)[0] == web_cart
    assert CartPosition.objects.filter(cart_id=web_cart, item=ticket).count() == 1
    assert not CartPosition.objects.filter(item=resale_item).exists()


@pytest.mark.django_db
def test_page_is_on_the_redesign_frame(client, event, ticket, resale_item):
    make_offers(event, ticket, 1)
    r = client.get(PAGE)
    html = r.content.decode()
    doc = soup(r)
    assert doc.select_one('[data-frame="shop"]') is not None
    assert 'pretixplugins/resale/resale.css' in html
    assert 'bootstrap' not in html.lower()
    assert doc.select_one('header.event-head h1.event-name') is not None
    assert doc.select_one('a.shop-back') is not None
    # No inline script or style: pretix's Content-Security-Policy forbids them.
    assert [s for s in doc.select('script:not([src])') if s.get('type') != 'text/plain'] == []
    assert doc.select('[style]') == []


@pytest.mark.django_db
def test_page_stylesheet_is_served(client, event, ticket, resale_item):
    from django.contrib.staticfiles import finders
    assert finders.find('pretixplugins/resale/resale.css') is not None


@contextlib.contextmanager
def service_fee(amount=Decimal('1.00'), tax_rule=None):
    """A service fee of one euro per admission ticket among the `positions`
    the signal receives, as pretix_servicefees computes it for an order (this
    test environment has no such plugin). Like the real cart receiver, the
    cart's signal ignores the positions it is sent and reads the visitor's
    own cart, which is how the page once showed the wrong fee."""
    def stub(own_cart_only):
        signal = mock.Mock()

        def send(sender, request=None, positions=None, **kwargs):
            if own_cart_only:
                from pretix.presale.views import get_cart
                positions = list(get_cart(request))
            count = len([p for p in positions if p.item.admission])
            if not count:
                return []
            return [(None, [OrderFee(
                fee_type=OrderFee.FEE_TYPE_SERVICE, value=amount * count, tax_rate=Decimal('0.00'), tax_rule=tax_rule,
                tax_value=Decimal('0.00'),
            )])]

        signal.send.side_effect = send
        return signal

    with mock.patch('pretix.base.services.cart.fee_calculation_for_cart', stub(True)), \
            mock.patch('pretix.base.services.orders.order_fee_calculation', stub(False)), \
            mock.patch('pretix.plugins.resale.views.order_fee_calculation', stub(False)):
        yield


@pytest.mark.django_db
def test_page_fee_is_for_one_ticket_whatever_the_visitors_cart_holds(client, event, ticket, resale_item):
    make_offers(event, ticket, 1)
    with service_fee():
        assert 'plus €1.00 service fee' in text(client.get(PAGE))
        client.post('/dummy/dummy/cart/add', {'item_%d' % ticket.pk: '2'}, follow=True)
        assert CartPosition.objects.filter(item=ticket).count() == 2
        notes = [n.get_text(strip=True) for n in soup(client.get(PAGE)).select('.ticket .ticket-price .note')]
    assert notes == ['plus €1.00 service fee']


@pytest.mark.django_db
def test_service_fee_applies_to_resale_orders(client, event, ticket, resale_item):
    make_offers(event, ticket, 1)
    with service_fee():
        assert '1.00' in soup(client.get(PAGE)).select_one('.ticket').get_text()
        assert 'service fee' in soup(client.get(PAGE)).select_one('.ticket').get_text()
        client.post(ADD, buy(resale_item))
        session = client.session
        session['carts'][current_cart(client, event)[0]]['email'] = 'buyer@example.org'
        session.save()
        r = client.post('/dummy/dummy/checkout/payment/', {
            'payment': 'banktransfer', 'place_order': '1', 'shown_total': '20.50',
        })
    assert r.status_code == 302 and '/order/' in r['Location'], (r['Location'], [str(m) for m in r.wsgi_request._messages])
    order = Order.objects.get(all_positions__item=resale_item)
    assert order.sales_channel.identifier == 'resale'
    assert [(f.fee_type, f.value) for f in order.fees.all()] == [(OrderFee.FEE_TYPE_SERVICE, Decimal('1.00'))]
    assert order.total == Decimal('20.50')


@pytest.mark.django_db
def test_page_shows_no_fee_line_without_a_fee(client, event, ticket, resale_item):
    make_offers(event, ticket, 1)
    assert 'service fee' not in text(client.get(PAGE))


@pytest.mark.django_db
def test_resale_checkout_offers_a_payment_method(client, event, ticket, resale_item):
    make_offers(event, ticket, 1)
    client.post(ADD, buy(resale_item))
    session = client.session
    session['carts'][current_cart(client, event)[0]]['email'] = 'buyer@example.org'
    session.save()
    r = client.get('/dummy/dummy/checkout/payment/')
    assert r.status_code == 200
    assert r.wsgi_request.sales_channel.identifier == 'resale'
    assert soup(r).select_one('input[name=payment][value=banktransfer]') is not None


NO_VOUCHERS = 'Vouchers cannot be used for resale tickets.'


@pytest.mark.django_db
def test_a_voucher_on_a_resale_cart_is_refused_at_the_checkout(client, event, ticket, resale_item):
    """The voucher would lower the buyer's price, not the seller's refund."""
    from pretix.base.services.orders import OrderError
    from pretix.base.signals import validate_order

    make_offers(event, ticket, 1)
    event.vouchers.create(code='ALL', price_mode='set', value=Decimal('1.00'))
    client.post(ADD, buy(resale_item))
    client.post('/dummy/dummy/cart/voucher', {'voucher': 'ALL'})
    cart = CartPosition.objects.filter(cart_id=current_cart(client, event)[0])
    assert cart.get().voucher is not None
    r = client.get('/dummy/dummy/checkout/start', follow=True)
    assert NO_VOUCHERS in text(r)
    assert r.redirect_chain[-1][0].split('?')[0] == '/dummy/dummy/'
    with pytest.raises(OrderError, match=NO_VOUCHERS):
        validate_order.send(event, positions=cart, payments=[])


@pytest.mark.django_db
def test_a_voucher_on_a_shop_cart_still_applies(client, event, ticket, resale_item):
    event.vouchers.create(code='ALL', price_mode='set', value=Decimal('1.00'))
    client.post('/dummy/dummy/cart/add', {'item_%d' % ticket.pk: '1'}, follow=True)
    client.post('/dummy/dummy/cart/voucher', {'voucher': 'ALL'})
    assert CartPosition.objects.get().price == Decimal('1.00')
    assert NO_VOUCHERS not in text(client.get('/dummy/dummy/checkout/start', follow=True))


@pytest.mark.django_db
def test_adding_a_web_ticket_after_a_resale_ticket_starts_a_web_cart(client, event, ticket, resale_item):
    make_offers(event, ticket, 1)
    client.post(ADD, buy(resale_item))
    resale_cart = current_cart(client, event)[0]
    client.post('/dummy/dummy/cart/add', {'item_%d' % ticket.pk: '1'}, follow=True)
    cart_id, cart = current_cart(client, event)
    assert cart_id != resale_cart
    assert 'sales_channel' not in cart
    assert not CartPosition.objects.filter(cart_id=resale_cart).exists()
    assert list(CartPosition.objects.filter(cart_id=cart_id).values_list('item_id', flat=True)) == [ticket.pk]


@pytest.mark.django_db
def test_no_waiting_list_on_the_resale_page(client, event, ticket, resale_item):
    resale_item.allow_waitinglist = True
    resale_item.save()
    event.settings.waiting_list_enabled = True
    r = client.get(PAGE)
    assert 'Sold out' in text(r)
    assert 'waiting list' not in text(r).lower()
    assert soup(r).select('a[href*="waitinglist"]') == []
    make_offers(event, ticket, 1)
    r = client.get(PAGE)
    assert 'waiting list' not in text(r).lower()
    assert soup(r).select('a[href*="waitinglist"]') == []


@pytest.mark.django_db
def test_the_page_has_a_route_name(event):
    assert eventreverse(event, 'plugins:resale:page') == PAGE


# The shop's own sale: resale never outlasts it.


@pytest.mark.django_db
def test_closed_when_the_shops_sale_has_ended(client, event, ticket, resale_item):
    make_offers(event, ticket, 1)
    client.post('/dummy/dummy/cart/add', {'item_%d' % ticket.pk: '1'}, follow=True)
    web_cart = current_cart(client, event)[0]
    event.presale_end = now() - timedelta(minutes=1)
    event.save()
    event.settings.resale_ends = now() + timedelta(days=1)
    r = client.get(PAGE)
    assert r.status_code == 200
    assert CLOSED in text(r)
    assert soup(r).select('.ticket') == []
    r = client.post(ADD, buy(resale_item))
    assert r.status_code == 302
    assert current_cart(client, event)[0] == web_cart
    assert CartPosition.objects.filter(cart_id=web_cart, item=ticket).count() == 1
    assert not CartPosition.objects.filter(item=resale_item).exists()
    assert soup(client.get('/dummy/dummy/')).select_one('a[href="%s"]' % PAGE) is None


@pytest.mark.django_db
def test_closed_when_the_last_payment_date_has_passed(client, event, ticket, resale_item):
    from pretix.base.reldate import RelativeDate, RelativeDateWrapper
    make_offers(event, ticket, 1)
    event.settings.resale_ends = now() + timedelta(days=1)
    event.settings.payment_term_last = RelativeDateWrapper(RelativeDate(
        days=1, time=None, base_date_name='date_from', minutes=None, is_after=False,
    ))
    assert CLOSED not in text(client.get(PAGE))
    event.date_from = now() - timedelta(days=3)
    event.date_to = now() + timedelta(days=30)
    event.save()
    assert CLOSED in text(client.get(PAGE))


@pytest.mark.django_db
def test_a_failed_add_leaves_a_web_cart_not_a_resale_one(client, event, ticket, resale_item):
    from pretix.base.services.cart import CartError
    make_offers(event, ticket, 1)
    client.post('/dummy/dummy/cart/add', {'item_%d' % ticket.pk: '1'}, follow=True)
    with mock.patch('pretix.plugins.resale.views.CartManager.commit', side_effect=CartError('The last one is gone.')):
        r = client.post(ADD, buy(resale_item), follow=True)
    assert 'The last one is gone.' in text(r)
    cart_id, cart = current_cart(client, event)
    assert 'sales_channel' not in cart
    # The visitor's shop cart is as it was.
    assert CartPosition.objects.get().cart_id == cart_id
    assert CartPosition.objects.get().item == ticket


@pytest.mark.django_db
def test_fee_is_shown_net_when_the_price_is(client, event, ticket, resale_item):
    make_offers(event, ticket, 1)
    rule = event.tax_rules.create(rate=Decimal('25.00'), name='VAT')

    def priced_fee(*args, **kwargs):
        return [(None, [OrderFee(fee_type=OrderFee.FEE_TYPE_SERVICE, value=Decimal('1.25'), tax_rule=rule)])]

    stub = mock.Mock()
    stub.send.side_effect = priced_fee
    with mock.patch('pretix.plugins.resale.views.order_fee_calculation', stub):
        assert 'plus €1.25 service fee' in text(client.get(PAGE))
        event.settings.display_net_prices = True
        assert 'plus €1.00 service fee' in text(client.get(PAGE))


@pytest.mark.django_db
def test_product_outside_its_own_sale_dates_is_not_sold(client, event, ticket, resale_item):
    make_offers(event, ticket, 1)
    resale_item.available_until = now() - timedelta(minutes=1)
    resale_item.save()
    r = client.get(PAGE)
    row = soup(r).select_one('.ticket')
    assert 'Sold out' in row.get_text()
    assert 'left' not in row.get_text()
    assert row.select('button') == []
    client.post(ADD, buy(resale_item))
    assert not CartPosition.objects.exists()


@pytest.mark.django_db
def test_no_notice_on_a_resale_cart(client, event, ticket, resale_item):
    make_offers(event, ticket, 2)
    client.post(ADD, buy(resale_item))
    assert CartPosition.objects.filter(item=resale_item).count() == 1
    assert NOTICE not in text(client.get(PAGE))


@pytest.mark.django_db
def test_closed_before_the_shops_sale_starts(client, event, ticket, resale_item):
    make_offers(event, ticket, 1)
    client.post('/dummy/dummy/cart/add', {'item_%d' % ticket.pk: '1'}, follow=True)
    web_cart = current_cart(client, event)[0]
    event.presale_start = now() + timedelta(hours=1)
    event.save()
    event.settings.resale_starts = now() - timedelta(days=1)
    r = client.get(PAGE)
    assert r.status_code == 200
    assert CLOSED in text(r)
    assert soup(r).select('.ticket') == []
    client.post(ADD, buy(resale_item))
    assert current_cart(client, event)[0] == web_cart
    assert not CartPosition.objects.filter(item=resale_item).exists()
    assert soup(client.get('/dummy/dummy/')).select_one('a[href="%s"]' % PAGE) is None


@pytest.mark.django_db
def test_an_add_replaces_the_shop_cart_once_it_succeeds(client, event, ticket, resale_item):
    make_offers(event, ticket, 1)
    client.post('/dummy/dummy/cart/add', {'item_%d' % ticket.pk: '1'}, follow=True)
    old = current_cart(client, event)[0]
    client.post(ADD, buy(resale_item))
    cart_id, cart = current_cart(client, event)
    assert cart_id != old
    assert cart['sales_channel'] == 'resale'
    position = CartPosition.objects.get()
    assert (position.item, position.cart_id) == (resale_item, cart_id)
    session = CheckoutSession.objects.get(cart_id=cart_id)
    assert session.sales_channel.identifier == 'resale'


@pytest.mark.django_db
def test_a_failed_add_deletes_positions_the_commit_left(client, event, ticket, resale_item):
    from pretix.base.services.cart import CartError
    make_offers(event, ticket, 1)
    old = web_cart_with_a_ticket(client, event, ticket)
    seen = {}

    def commit_then_fail(manager):
        seen['cart_id'] = manager.cart_id
        CartPosition.objects.create(
            event=event, cart_id=manager.cart_id, item=resale_item, price=Decimal('19.50'),
            expires=now() + timedelta(minutes=10),
        )
        raise CartError('Gone after all.')

    with mock.patch('pretix.plugins.resale.views.CartManager.commit', commit_then_fail):
        client.post(ADD, buy(resale_item))
    assert not CartPosition.objects.filter(cart_id=seen['cart_id']).exists()
    cart_id, cart = current_cart(client, event)
    assert cart_id == old
    assert 'sales_channel' not in cart


@pytest.mark.django_db
def test_page_fee_is_rounded_as_the_order_rounds_it(client, event, ticket, resale_item):
    # 2.54 and 5.00 at 19%: the rounded net sum has a gross total one cent
    # below the lines' sum, and the larger line, the fee, takes the cent.
    rule = event.tax_rules.create(rate=Decimal('19.00'), name='VAT')
    resale_item.tax_rule = rule
    resale_item.default_price = Decimal('2.54')
    resale_item.save()
    event.settings.tax_rounding = 'sum_by_net'
    make_offers(event, ticket, 1)
    with service_fee(amount=Decimal('5.00'), tax_rule=rule):
        assert 'plus €4.99 service fee' in text(client.get(PAGE))
        client.post(ADD, buy(resale_item))
        session = client.session
        session['carts'][current_cart(client, event)[0]]['email'] = 'buyer@example.org'
        session.save()
        r = client.post('/dummy/dummy/checkout/payment/', {
            'payment': 'banktransfer', 'place_order': '1', 'shown_total': '7.53',
        })
    assert r.status_code == 302 and '/order/' in r['Location']
    order = Order.objects.get(all_positions__item=resale_item)
    assert [f.value for f in order.fees.all()] == [Decimal('4.99')]


@pytest.mark.django_db
def test_the_old_dutch_path_is_gone(client, event, ticket, resale_item):
    assert client.get('/dummy/dummy/doorverkoop/').status_code == 404
    assert client.post('/dummy/dummy/doorverkoop/add/', {'item': resale_item.pk}).status_code == 404
    assert client.get(PAGE).status_code == 200


# Several tickets in one order, with the shop's steppers.


@pytest.fixture
def second_resale_item(event):
    channel = event.organizer.sales_channels.get(identifier='resale')
    other = event.items.create(name='Bites & Beats', default_price=Decimal('44.50'), admission=True)
    event.quotas.create(name='Shop 2', size=10).items.add(other)
    item = event.items.create(name='Bites & Beats (resale)', default_price=Decimal('44.50'), admission=True,
                              all_sales_channels=False)
    item.limit_sales_channels.add(channel)
    event.quotas.create(name='Resale 2', size=0).items.add(item)
    mapping = json.loads(event.settings.resale_map)
    mapping[str(other.pk)] = item.pk
    event.settings.resale_map = json.dumps(mapping)
    return other, item


@pytest.mark.django_db
def test_two_tickets_of_one_product_in_one_order(client, event, ticket, resale_item):
    make_offers(event, ticket, 3)
    r = client.post(ADD, buy(resale_item, 2))
    assert r.status_code == 302 and r['Location'].endswith('/checkout/start')
    cart_id, cart = current_cart(client, event)
    assert cart['sales_channel'] == 'resale'
    assert list(CartPosition.objects.filter(cart_id=cart_id).values_list('item_id', flat=True)) == [
        resale_item.pk, resale_item.pk]
    assert soup(client.get(PAGE)).select_one('.stepper input')['max'] == '1'


@pytest.mark.django_db
def test_one_each_of_two_products(client, event, ticket, resale_item, second_resale_item):
    other, other_resale = second_resale_item
    make_offers(event, ticket, 1)
    make_offers(event, other, 1, code='OTH')
    r = client.post(ADD, {**buy(resale_item), **buy(other_resale)})
    assert r['Location'].endswith('/checkout/start')
    cart_id = current_cart(client, event)[0]
    assert sorted(CartPosition.objects.filter(cart_id=cart_id).values_list('item_id', flat=True)) == sorted(
        [resale_item.pk, other_resale.pk])


@pytest.mark.django_db
def test_a_count_above_free_is_refused_with_nothing_added(client, event, ticket, resale_item):
    make_offers(event, ticket, 2)
    client.post('/dummy/dummy/cart/add', {'item_%d' % ticket.pk: '1'}, follow=True)
    web_cart = current_cart(client, event)[0]
    r = client.post(ADD, buy(resale_item, 3), follow=True)
    assert r.status_code == 200
    assert not CartPosition.objects.filter(item=resale_item).exists()
    assert current_cart(client, event)[0] == web_cart
    assert CartPosition.objects.filter(cart_id=web_cart, item=ticket).count() == 1
    assert 'There are not enough of these tickets free any more. Please choose again.' in text(r)


@pytest.mark.django_db
def test_a_count_above_the_limit_per_order_fails_as_the_cart_fails(client, event, ticket, resale_item):
    make_offers(event, ticket, 3)
    resale_item.max_per_order = 1
    resale_item.save()
    assert soup(client.get(PAGE)).select_one('.stepper input')['max'] == '1'
    r = client.post(ADD, buy(resale_item, 2), follow=True)
    assert not CartPosition.objects.filter(item=resale_item).exists()
    # The visitor had no cart and still has none.
    assert current_cart(client, event) == (None, None)
    assert 'You cannot select more than 1 item of the product Beats only (resale).' in text(r)


@pytest.mark.django_db
def test_all_zeros_stay_on_the_page(client, event, ticket, resale_item):
    make_offers(event, ticket, 1)
    client.post('/dummy/dummy/cart/add', {'item_%d' % ticket.pk: '1'}, follow=True)
    web_cart = current_cart(client, event)[0]
    r = client.post(ADD, buy(resale_item, 0))
    assert r.status_code == 302 and r['Location'].endswith('/resale/')
    r = client.post(ADD, buy(resale_item, 0), follow=True)
    assert 'You did not select any products.' in text(r)
    assert current_cart(client, event)[0] == web_cart
    assert CartPosition.objects.filter(cart_id=web_cart, item=ticket).count() == 1


@pytest.mark.django_db
def test_the_steppers_max_is_the_free_count(client, event, ticket, resale_item, second_resale_item):
    other, other_resale = second_resale_item
    make_offers(event, ticket, 4)
    make_offers(event, other, 1, code='OTH')
    doc = soup(client.get(PAGE))
    assert doc.select_one('input[name=item_%d]' % resale_item.pk)['max'] == '4'
    assert doc.select_one('input[name=item_%d]' % other_resale.pk)['max'] == '1'
    assert any('stepper.js' in s['src'] for s in doc.select('script[type=module][src]'))


@pytest.mark.django_db
def test_the_steppers_max_is_the_events_limit_per_order_when_lower(client, event, ticket, resale_item):
    make_offers(event, ticket, 4)
    event.settings.max_items_per_order = 3
    assert soup(client.get(PAGE)).select_one('.stepper input')['max'] == '3'


@pytest.mark.django_db
def test_a_row_without_a_free_place_has_no_stepper(client, event, ticket, resale_item):
    r = client.get(PAGE)
    assert soup(r).select('.stepper') == []
    stepper_form = soup(r).select_one('form[action$="resale/add/"]')
    assert stepper_form is not None
    assert stepper_form.select('article.ticket.is-out')
    assert stepper_form.select('button') == []


# The add view's guards: each leaves the visitor's cart as it was.


def web_cart_with_a_ticket(client, event, ticket):
    client.post('/dummy/dummy/cart/add', {'item_%d' % ticket.pk: '1'}, follow=True)
    return current_cart(client, event)[0]


def assert_refused_untouched(client, event, ticket, web_cart, response, message):
    assert message in text(response)
    assert not CartPosition.objects.filter(item__name__contains='resale').exists()
    assert current_cart(client, event)[0] == web_cart
    assert CartPosition.objects.filter(cart_id=web_cart, item=ticket).count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize('value', ['abc', '1.5', '1_0', '١', ' 1 2', '+1'])
def test_a_count_that_is_not_ascii_digits_is_refused(client, event, ticket, resale_item, value):
    make_offers(event, ticket, 3)
    web_cart = web_cart_with_a_ticket(client, event, ticket)
    r = client.post(ADD, {'item_%d' % resale_item.pk: value}, follow=True)
    assert_refused_untouched(client, event, ticket, web_cart, r, 'Please enter numbers only.')


@pytest.mark.django_db
def test_a_negative_count_is_refused(client, event, ticket, resale_item):
    make_offers(event, ticket, 3)
    web_cart = web_cart_with_a_ticket(client, event, ticket)
    r = client.post(ADD, {'item_%d' % resale_item.pk: '-1'}, follow=True)
    assert_refused_untouched(client, event, ticket, web_cart, r, 'Please enter positive numbers only.')


@pytest.mark.django_db
def test_a_field_that_is_not_a_listed_resale_product_is_ignored(client, event, ticket, resale_item):
    make_offers(event, ticket, 3)
    web_cart = web_cart_with_a_ticket(client, event, ticket)
    r = client.post(ADD, {'item_%d' % ticket.pk: '2', 'item_999999': '1'}, follow=True)
    assert_refused_untouched(client, event, ticket, web_cart, r, 'You did not select any products.')
    assert CartPosition.objects.count() == 1


# The event page's button and the page's look (Task 11b).

EVENT_PAGE = '/dummy/dummy/'


def chips(client):
    return soup(client.get(EVENT_PAGE)).select('main .chips > a')


@pytest.mark.django_db
def test_event_page_has_a_resale_button_beside_voucher_while_open(client, event, ticket, resale_item):
    event.vouchers.create(code='FRIEND')
    voucher, resale = chips(client)
    assert voucher.get('data-dialog') == 'code-dialog'
    assert resale['href'] == PAGE and resale['class'] == ['btn-chip']
    assert resale.select_one('i.fa-solid.fa-arrows-rotate[aria-hidden="true"]') is not None
    assert resale.get_text(strip=True) == 'Resale'


@pytest.mark.django_db
def test_event_page_has_no_resale_button_when_closed(client, event, ticket, resale_item):
    event.settings.resale_enabled = False
    assert soup(client.get(EVENT_PAGE)).select('a[href="%s"]' % PAGE) == []
    event.settings.resale_enabled = True
    event.settings.resale_ends = now() - timedelta(minutes=1)
    assert soup(client.get(EVENT_PAGE)).select('a[href="%s"]' % PAGE) == []
    # Without vouchers or another button there are no chips at all.
    assert soup(client.get(EVENT_PAGE)).select_one('.chips') is None


@pytest.mark.django_db
def test_event_page_has_no_resale_panel(client, event, ticket, resale_item):
    doc = soup(client.get(EVENT_PAGE))
    assert 'Sold out? Try resale' not in doc.get_text()
    assert 'Go to resale' not in doc.get_text()
    [link] = doc.select('a[href="%s"]' % PAGE)
    assert link.find_parent(class_='chips') is not None


@pytest.mark.django_db
def test_page_shows_the_event_head_and_back_link(client, event, ticket, resale_item):
    event.location = 'Winselingseweg 47, Nijmegen'
    event.save()
    r = client.get(PAGE)
    doc = soup(r)
    head = doc.select_one('main header.event-head')
    assert head.select_one('h1.event-name').get_text(strip=True) == 'Dummy'
    assert 'Winselingseweg 47, Nijmegen' in head.get_text()
    assert str(event.date_from.year) in head.get_text()
    back = doc.select_one('a.shop-back')
    assert back['href'] == EVENT_PAGE and back.get_text(strip=True) == 'Back to the shop'
    assert [h.get_text(strip=True) for h in doc.select('h1')] == ['Dummy']
    assert doc.select_one('.page-title') is None
    assert doc.title.get_text().strip().startswith('Resale')


def handed_over(event, ticket, resale_item, state, code):
    order = Order.objects.create(
        code=code, event=event, email='seller@example.org', status=Order.STATUS_PAID,
        datetime=now(), expires=now() + timedelta(days=10), total=Decimal('19.50'), locale='en',
        sales_channel=event.organizer.sales_channels.get(identifier='web'),
    )
    position = OrderPosition.objects.create(order=order, item=ticket, price=Decimal('19.50'))
    return ResaleOffer.objects.create(event=event, position=position, resale_item=resale_item, state=state,
                                      item=ticket, price=position.price, refund_amount=Decimal('17.50'))


def wanting(event, email, items):
    alert = ResaleAlert.objects.create(event=event, email=email, locale='en')
    alert.items.add(*items)
    return alert


def stats(client):
    node = soup(client.get(PAGE)).select_one('.list-head .stats')
    return node.get_text(' ', strip=True) if node else None


@pytest.mark.django_db
def test_list_head_counts_sold_and_wanted(client, event, ticket, resale_item):
    for n, state in enumerate([ResaleOffer.STATE_SOLD, ResaleOffer.STATE_REFUNDING, ResaleOffer.STATE_REFUNDED,
                               ResaleOffer.STATE_REFUND_FAILED, ResaleOffer.STATE_WITHDRAWN]):
        handed_over(event, ticket, resale_item, state, 'HAND%d' % n)
    make_offers(event, ticket, 1)
    wanting(event, 'ann@example.org', [resale_item])
    wanting(event, 'bob@example.org', [resale_item])
    wanting(event, 'nobody@example.org', [])
    # Another event's offers and alerts are not counted.
    other = Event.objects.create(organizer=event.organizer, name='Other', slug='other', date_from=now())
    wanting(other, 'ann@example.org', [resale_item])
    assert stats(client) == '4 sold · 2 wanted'


@pytest.mark.django_db
def test_list_head_hides_zero_parts(client, event, ticket, resale_item):
    assert stats(client) is None
    # The alert button stays while a product is sold out.
    assert soup(client.get(PAGE)).select_one('.list-head a.btn-chip') is not None
    wanting(event, 'ann@example.org', [resale_item])
    assert stats(client) == '1 wanted'
    ResaleAlert.objects.all().delete()
    handed_over(event, ticket, resale_item, ResaleOffer.STATE_SOLD, 'HAND1')
    assert stats(client) == '1 sold'


@pytest.mark.django_db
def test_sold_out_row_is_dimmed_and_reads_sold_out(client, event, ticket, resale_item, second_resale_item):
    other, other_resale = second_resale_item
    make_offers(event, other, 1, code='OTH')
    doc = soup(client.get(PAGE))
    out = doc.select_one('#resale-%d' % resale_item.pk)
    assert 'is-out' in out['class']
    assert out.select_one('.ticket-state').get_text(strip=True) == 'Sold out'
    assert out.select('.stepper') == [] and out.select('.badge') == []
    free = doc.select_one('#resale-%d' % other_resale.pk)
    assert 'is-out' not in free['class']
    assert free.select_one('.stepper') is not None and free.select('.badge') == []
    assert 'left' not in free.get_text()


@pytest.mark.django_db
def test_hold_line_names_the_reservation_period(client, event, ticket, resale_item):
    event.settings.reservation_time = 45
    line = ('These tickets are offered by visitors who cannot come themselves. '
            'Your cart holds them for you for 45 minutes.')
    make_offers(event, ticket, 1)
    doc = soup(client.get(PAGE))
    assert doc.select_one('form[action$="resale/add/"] .under-button').get_text(' ', strip=True) == line
    # Also with nothing free.
    CartPosition.objects.create(
        event=event, cart_id='other', item=resale_item, price=Decimal('19.50'), expires=now() + timedelta(minutes=10),
    )
    doc = soup(client.get(PAGE))
    assert doc.select_one('.under-button').get_text(' ', strip=True) == line


@pytest.mark.django_db
def test_no_checkout_button_when_nothing_is_free(client, event, ticket, resale_item):
    doc = soup(client.get(PAGE))
    form = doc.select_one('form[action$="resale/add/"]')
    assert form.select('button') == []
    assert 'Proceed to checkout' not in doc.get_text()
    make_offers(event, ticket, 1)
    form = soup(client.get(PAGE)).select_one('form[action$="resale/add/"]')
    assert [b.get_text(strip=True) for b in form.select('button[type=submit]')] == ['Proceed to checkout']
