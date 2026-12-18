#
# This file is part of pretix (Community Edition).
#
# Copyright (C) 2014-2020  Raphael Michel and contributors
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
# warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU Affero General Public License for more
# details.
#
# You should have received a copy of the GNU Affero General Public License along with this program.  If not, see
# <https://www.gnu.org/licenses/>.
#
"""A shop page may start a visitor's cart in another sales channel, whose type
allows it (``SalesChannelType.presale_cart``). The cart and checkout pages then
run in that channel and the order is placed in it; every other shop page stays
in ``web``, and a ``web`` cart change on such a cart starts a fresh ``web``
cart."""
from datetime import datetime, timedelta, timezone

import pytest
from bs4 import BeautifulSoup
from django.test import RequestFactory
from django.urls import resolve
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base import channels
from pretix.base.channels import SalesChannelType
from pretix.base.models import (
    CartPosition, Event, Item, Order, OrderPosition, Organizer, Quota,
)
from pretix.base.signals import register_sales_channel_types
from pretix.presale.utils import CART_URL_NAMES, get_presale_sales_channel
from pretix.presale.views.cart import (
    cart_sales_channel_identifier, start_cart_in_sales_channel,
)
from pretix.testutils.sessions import add_cart_session

EVENT = '/dummy/dummy/'
NAMESPACE = 'a' * 16
# The widget's pages: the same pages under an unguessable cart namespace.
WIDGET = EVENT + 'w/%s/' % NAMESPACE


class CartChannelType(SalesChannelType):
    identifier = 'test'
    verbose_name = 'Test'
    presale_cart = True


class NoCartChannelType(SalesChannelType):
    identifier = 'nocart'
    verbose_name = 'No cart'


class ClassRegisteredChannelType(SalesChannelType):
    """Registered as a class, as tests/testdummy does: its presale_cart is the base
    class's property object, which is not True."""
    identifier = 'classtype'
    verbose_name = 'Class type'


def _register_test_channel_types(sender, **kwargs):
    return [CartChannelType(), NoCartChannelType(), ClassRegisteredChannelType]


@pytest.fixture
def channel_types():
    # get_all_sales_channel_types caches the registered types.
    channels._ALL_CHANNEL_TYPES = None
    register_sales_channel_types.connect(_register_test_channel_types, dispatch_uid='test_cart_sales_channel')
    yield
    register_sales_channel_types.disconnect(dispatch_uid='test_cart_sales_channel')
    channels._ALL_CHANNEL_TYPES = None


@pytest.fixture
def organizer(channel_types):
    return Organizer.objects.create(name='Dummy', slug='dummy', plugins='pretix.plugins.banktransfer')


@pytest.fixture
def event(organizer):
    event = Event.objects.create(
        organizer=organizer, name='Dummy', slug='dummy', live=True,
        date_from=datetime(now().year + 1, 12, 26, tzinfo=timezone.utc),
        plugins='pretix.plugins.banktransfer',
    )
    event.settings.set('timezone', 'UTC')
    event.settings.set('attendee_names_asked', False)
    event.settings.set('payment_banktransfer__enabled', True)
    event.settings.set('payment_banktransfer__restrict_to_sales_channels', ['web', 'test'])
    return event


def _product(event, name, channel):
    item = Item.objects.create(event=event, name=name, default_price=23, admission=True, all_sales_channels=False)
    item.limit_sales_channels.add(event.organizer.sales_channels.get(identifier=channel))
    quota = Quota.objects.create(event=event, name=name, size=10)
    quota.items.add(item)
    return item


@pytest.fixture
def web_product(event):
    return _product(event, 'Ticket', 'web')


@pytest.fixture
def channel_product(event):
    return _product(event, 'Channel ticket', 'test')


def _request(client, event, path=EVENT):
    """A request for `path` in the client's session, as the shop's views see it."""
    request = RequestFactory().get(path)
    request.session = client.session
    request.organizer = event.organizer
    request.event = event
    request.resolver_match = resolve(path)
    return request


def _start_channel_cart(client, event, identifier='test', path=EVENT):
    request = _request(client, event, path)
    with scopes_disabled():
        channel = event.organizer.sales_channels.get(identifier=identifier)
        cart_id = start_cart_in_sales_channel(request, channel)
    request.session.save()
    return cart_id


def _current_cart_id(client, event):
    return client.session.get('current_cart_event_{}'.format(event.pk))


def _add_position(event, cart_id, item):
    return CartPosition.objects.create(
        event=event, cart_id=cart_id, item=item, price=23, expires=now() + timedelta(minutes=10)
    )


def _place_order(client, event):
    session = client.session
    cart = session['carts'][session['current_cart_event_{}'.format(event.pk)]]
    cart['email'] = 'buyer@example.org'
    session.save()
    # The pay step chooses the method and places the order in one post.
    response = client.post('/dummy/dummy/checkout/payment/', {
        'payment': 'banktransfer', 'place_order': '1', 'shown_total': '23.00',
    })
    assert response.status_code == 302, response.content.decode()[-3000:]
    assert '/order/' in response['Location'], response['Location']
    return response


@pytest.mark.django_db
def test_shop_pages_run_in_web_by_default(client, event):
    client.get('/dummy/dummy/')
    request = _request(client, event)
    with scopes_disabled():
        for url_name in CART_URL_NAMES | {'event.index', 'event.cart.add'}:
            assert get_presale_sales_channel(request, url_name).identifier == 'web'
        assert cart_sales_channel_identifier(request) is None
    response = client.get('/dummy/dummy/cart/')
    assert response.wsgi_request.sales_channel.identifier == 'web'


@pytest.mark.django_db
def test_cart_and_checkout_run_in_the_carts_channel(client, event):
    _start_channel_cart(client, event)
    assert CART_URL_NAMES == {
        'event.cart.page', 'event.cart.remove', 'event.cart.voucher', 'event.cart.clear', 'event.cart.extend',
        'event.cart.download.answer', 'event.checkout.start', 'event.checkout',
    }
    request = _request(client, event)
    with scopes_disabled():
        assert cart_sales_channel_identifier(request) == 'test'
        for url_name in CART_URL_NAMES:
            assert get_presale_sales_channel(request, url_name).identifier == 'test', url_name
    response = client.get('/dummy/dummy/cart/')
    assert response.wsgi_request.sales_channel.identifier == 'test'


@pytest.mark.django_db
def test_event_index_stays_in_web_with_a_channel_cart(client, event):
    _start_channel_cart(client, event)
    request = _request(client, event)
    with scopes_disabled():
        for url_name in ('event.index', 'event.cart.add', 'event.cart.set', 'event.cart.create'):
            assert get_presale_sales_channel(request, url_name).identifier == 'web', url_name
    response = client.get('/dummy/dummy/')
    assert response.wsgi_request.sales_channel.identifier == 'web'


@pytest.mark.django_db
def test_channel_without_presale_cart_is_refused(client, event):
    client.get('/dummy/dummy/')
    with pytest.raises(ValueError):
        _start_channel_cart(client, event, identifier='nocart')
    with pytest.raises(ValueError):
        _start_channel_cart(client, event, identifier='web')


@pytest.mark.django_db
def test_order_is_placed_in_the_carts_channel(client, event, channel_product):
    cart_id = _start_channel_cart(client, event)
    with scopes_disabled():
        _add_position(event, cart_id, channel_product)
    _place_order(client, event)
    with scopes_disabled():
        order = Order.objects.get()
        assert order.sales_channel.identifier == 'test'
        assert [p.item for p in order.positions.all()] == [channel_product]
        assert not CartPosition.objects.filter(cart_id=cart_id).exists()


@pytest.mark.django_db
def test_starting_a_channel_cart_empties_the_previous_cart(client, event, web_product):
    client.post('/dummy/dummy/cart/add', {'item_%d' % web_product.pk: '1'}, follow=True)
    previous = _current_cart_id(client, event)
    with scopes_disabled():
        assert CartPosition.objects.filter(cart_id=previous).count() == 1
    cart_id = _start_channel_cart(client, event)
    assert cart_id != previous
    assert _current_cart_id(client, event) == cart_id
    assert previous not in client.session['carts']
    assert client.session['carts'][cart_id]['sales_channel'] == 'test'
    with scopes_disabled():
        assert not CartPosition.objects.filter(cart_id=previous).exists()


@pytest.mark.django_db
def test_environ_override_still_wins_in_tests(client, event):
    _start_channel_cart(client, event)
    response = client.get('/dummy/dummy/cart/', PRETIX_SALES_CHANNEL='nocart')
    assert response.wsgi_request.sales_channel.identifier == 'nocart'
    response = client.get('/dummy/dummy/', PRETIX_SALES_CHANNEL='test')
    assert response.wsgi_request.sales_channel.identifier == 'test'


@pytest.mark.django_db
@pytest.mark.parametrize('action', ['add', 'set'])
def test_web_add_on_a_channel_cart_starts_a_web_cart(client, event, web_product, channel_product, action):
    channel_cart = _start_channel_cart(client, event)
    with scopes_disabled():
        _add_position(event, channel_cart, channel_product)
    client.post('/dummy/dummy/cart/%s' % action, {'item_%d' % web_product.pk: '1'}, follow=True)
    web_cart = _current_cart_id(client, event)
    assert web_cart != channel_cart
    assert channel_cart not in client.session['carts']
    assert 'sales_channel' not in client.session['carts'][web_cart]
    with scopes_disabled():
        assert not CartPosition.objects.filter(cart_id=channel_cart).exists()
        assert [p.item for p in CartPosition.objects.filter(cart_id=web_cart)] == [web_product]
    response = client.get('/dummy/dummy/cart/')
    assert response.wsgi_request.sales_channel.identifier == 'web'


@pytest.mark.django_db
def test_web_create_on_a_channel_cart_starts_a_web_cart(client, event, channel_product):
    channel_cart = _start_channel_cart(client, event)
    with scopes_disabled():
        _add_position(event, channel_cart, channel_product)
    namespace = 'a' * 16
    session = client.session
    session['current_cart_event_{}_{}'.format(event.pk, namespace)] = channel_cart
    session.save()
    response = client.get('/dummy/dummy/w/%s/cart/create?ajax=1' % namespace)
    web_cart = response.json()['cart_id']
    assert web_cart != channel_cart
    assert 'sales_channel' not in client.session['carts'][web_cart]
    with scopes_disabled():
        assert not CartPosition.objects.filter(cart_id=channel_cart).exists()


@pytest.mark.django_db
def test_channel_order_never_holds_a_web_product(client, event, web_product, channel_product):
    channel_cart = _start_channel_cart(client, event)
    with scopes_disabled():
        _add_position(event, channel_cart, channel_product)
    client.post('/dummy/dummy/cart/add', {'item_%d' % web_product.pk: '1'}, follow=True)
    _place_order(client, event)
    with scopes_disabled():
        assert not OrderPosition.objects.filter(order__sales_channel__identifier='test').exists()
        order = Order.objects.get()
        assert order.sales_channel.identifier == 'web'
        assert [p.item for p in order.positions.all()] == [web_product]


@pytest.mark.django_db
def test_widget_pages_run_in_web_with_a_channel_cart_at_the_main_namespace(client, event):
    _start_channel_cart(client, event)
    for page in ('cart/', 'checkout/start'):
        response = client.get(WIDGET + page)
        assert response.wsgi_request.sales_channel.identifier == 'web', page
    response = client.get(EVENT + 'cart/')
    assert response.wsgi_request.sales_channel.identifier == 'test'


@pytest.mark.django_db
def test_a_channel_cart_in_a_namespace_runs_its_namespaced_pages_in_its_channel(client, event):
    client.get(EVENT)
    _start_channel_cart(client, event, path=WIDGET)
    for page in ('cart/', 'checkout/start'):
        response = client.get(WIDGET + page)
        assert response.wsgi_request.sales_channel.identifier == 'test', page
    response = client.get(EVENT + 'cart/')
    assert response.wsgi_request.sales_channel.identifier == 'web'


@pytest.mark.django_db
def test_class_registered_channel_type_holds_no_shop_cart(client, event):
    client.get(EVENT)
    with pytest.raises(ValueError):
        _start_channel_cart(client, event, identifier='classtype')
    # A cart whose session names the type, as if it had been started in it.
    add_cart_session(client, event, {'sales_channel': 'classtype'})
    response = client.get(EVENT + 'cart/')
    assert response.wsgi_request.sales_channel.identifier == 'web'


@pytest.mark.django_db
def test_invalidated_login_cart_runs_in_web(client, event, channel_product):
    channel_cart = _start_channel_cart(client, event)
    with scopes_disabled():
        _add_position(event, channel_cart, channel_product)
    session = client.session
    session['carts'][channel_cart].update({'customer_cart_tied_to_login': True, 'customer': 1})
    session.save()
    # Not logged in: pretix treats the cart's session data as empty, so its
    # channel goes with it and the cart and checkout pages run in web.
    for page in ('cart/', 'checkout/start'):
        response = client.get(EVENT + page)
        assert response.wsgi_request.sales_channel.identifier == 'web', page


def _basket_forms(response):
    doc = BeautifulSoup(response.content.decode(), 'lxml')
    return doc.select('.basket form[action*="cart/set"]'), doc.select('.basket form[action*="cart/remove"]')


@pytest.mark.django_db
def test_a_channel_carts_basket_has_no_steppers(client, event, channel_product):
    channel_cart = _start_channel_cart(client, event)
    with scopes_disabled():
        position = _add_position(event, channel_cart, channel_product)
    steppers, removes = _basket_forms(client.get(EVENT + 'cart/'))
    assert steppers == []
    assert removes
    assert {f.select_one('button[name="id"]')['value'] for f in removes} == {str(position.pk)}
    assert {f.select_one('button[name="id"]')['aria-label'] for f in removes} == {'Remove Channel ticket from your cart'}


@pytest.mark.django_db
def test_a_channel_carts_bin_on_a_line_of_two_removes_one(client, event, channel_product):
    channel_cart = _start_channel_cart(client, event)
    with scopes_disabled():
        _add_position(event, channel_cart, channel_product)
        _add_position(event, channel_cart, channel_product)
    steppers, removes = _basket_forms(client.get(EVENT + 'cart/'))
    assert steppers == []
    labels = {f.select_one('button[name="id"]')['aria-label'] for f in removes}
    assert labels == {'Remove one Channel ticket from your cart'}


@pytest.mark.django_db
def test_a_channel_carts_basket_on_the_event_page_has_no_steppers(client, event, channel_product):
    # The event page runs in web; the basket follows the cart's channel, not the page's.
    channel_cart = _start_channel_cart(client, event)
    with scopes_disabled():
        position = _add_position(event, channel_cart, channel_product)
    response = client.get(EVENT)
    assert response.wsgi_request.sales_channel.identifier == 'web'
    steppers, removes = _basket_forms(response)
    assert steppers == []
    assert {f.select_one('button[name="id"]')['value'] for f in removes} == {str(position.pk)}


@pytest.mark.django_db
def test_a_web_carts_basket_keeps_its_steppers(client, event, web_product):
    client.post(EVENT + 'cart/add', {'item_%d' % web_product.pk: '1'}, follow=True)
    steppers, removes = _basket_forms(client.get(EVENT + 'cart/'))
    assert steppers
    assert removes == []
