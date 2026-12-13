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
from datetime import timedelta

import pytest
from bs4 import BeautifulSoup
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import Voucher


@pytest.fixture
def ticket(event):
    with scopes_disabled():
        item = event.items.create(name='Regular ticket', default_price=25)
        quota = event.quotas.create(name='Tickets', size=100)
        quota.items.add(item)
    return item


def set_phase(event, name):
    """Puts the event in a phase: the link time and sale start around now."""
    event.settings.preregistration_enabled = True
    if name == 'signup':
        event.settings.preregistration_links_at = now() + timedelta(days=1)
        event.presale_start = now() + timedelta(days=2)
    elif name == 'headstart':
        event.settings.preregistration_links_at = now() - timedelta(hours=1)
        event.presale_start = now() + timedelta(days=1)
    elif name == 'open':
        event.settings.preregistration_links_at = now() - timedelta(days=2)
        event.presale_start = now() - timedelta(days=1)
    event.save()


def shop_page(client, event, path=''):
    r = client.get('/{}/{}/{}'.format(event.organizer.slug, event.slug, path))
    assert r.status_code == 200
    return BeautifulSoup(r.content.decode(), 'lxml')


@pytest.mark.django_db
def test_signup_block_before_link_time(client, event, ticket):
    set_phase(event, 'signup')
    doc = shop_page(client, event)
    block = doc.select_one('#preregistration-signup')
    assert block is not None
    assert block.select_one('h2').get_text(strip=True) == 'Sign up for the presale'
    form = block.select_one('form')
    assert form['method'] == 'post'
    assert form['action'] == '/{}/{}/preregistration/'.format(event.organizer.slug, event.slug)
    assert form.select_one('input[name="csrfmiddlewaretoken"]') is not None
    email = form.select_one('input[name="email"]')
    assert email['type'] == 'email' and email.has_attr('required')
    honeypot = form.select_one('input[name="website"]')
    assert 'hidden' in honeypot['class']
    assert honeypot['tabindex'] == '-1' and honeypot['autocomplete'] == 'off'
    assert form.select_one('button[type="submit"]') is not None
    assert doc.select_one('#preregistration-notice') is None


@pytest.mark.django_db
def test_notice_during_head_start_with_public_time(client, event, ticket):
    set_phase(event, 'headstart')
    doc = shop_page(client, event)
    notice = doc.select_one('#preregistration-notice')
    assert notice is not None
    assert 'The presale for those who signed up is running.' in notice.get_text(' ', strip=True)
    start = event.presale_start.astimezone(event.timezone)
    assert notice.select_one('time[datetime="{}"]'.format(start.strftime('%Y-%m-%d'))) is not None
    assert notice.select_one('time[datetime="{}"]'.format(start.strftime('%H:%M'))) is not None
    assert notice.select_one('form') is None
    assert doc.select_one('#preregistration-signup') is None


@pytest.mark.django_db
def test_no_block_after_sale_start(client, event, ticket):
    set_phase(event, 'open')
    doc = shop_page(client, event)
    assert doc.select_one('#preregistration-signup') is None
    assert doc.select_one('#preregistration-notice') is None


@pytest.mark.django_db
def test_no_block_without_a_sale_start(client, event, ticket):
    set_phase(event, 'signup')
    event.presale_start = None
    event.save()
    doc = shop_page(client, event)
    assert doc.select_one('#preregistration-signup') is None
    assert doc.select_one('#preregistration-notice') is None


@pytest.mark.django_db
def test_no_block_when_disabled(client, event, ticket):
    set_phase(event, 'signup')
    event.settings.preregistration_enabled = False
    doc = shop_page(client, event)
    assert doc.select_one('#preregistration-signup') is None
    assert doc.select_one('#preregistration-notice') is None


@pytest.mark.django_db
def test_no_block_without_the_plugin(client, event, ticket):
    set_phase(event, 'signup')
    event.plugins = ''
    event.save()
    doc = shop_page(client, event)
    assert doc.select_one('#preregistration-signup') is None


@pytest.mark.django_db
@pytest.mark.parametrize('name', ['signup', 'headstart'])
def test_cards_show_not_available_yet_with_prices_before_start(client, event, ticket, name):
    set_phase(event, name)
    doc = shop_page(client, event)
    card = doc.select_one('#product-item_{}'.format(ticket.pk))
    assert '25.00' in card.select_one('.ticket-price').get_text()
    assert card.select_one('input[name="item_{}"]'.format(ticket.pk)).has_attr('disabled')
    assert doc.select_one('#btn-add-to-cart') is None
    assert 'The booking period for this event will start on' in doc.select_one('.alert-info').get_text(' ', strip=True)


@pytest.mark.django_db
def test_personal_link_page_sells_during_head_start(client, event, ticket):
    set_phase(event, 'headstart')
    with scopes_disabled():
        voucher = Voucher.objects.create(event=event, item=ticket, max_usages=4, allow_before_presale_start=True)
    doc = shop_page(client, event, 'redeem?voucher={}'.format(voucher.code))
    stepper = doc.select_one('input[name="item_{}"][type="number"]'.format(ticket.pk))
    assert stepper is not None and not stepper.has_attr('disabled')
    assert doc.select_one('#btn-add-to-cart') is not None


@pytest.mark.django_db
@pytest.mark.parametrize('locale,signup,notice', [
    ('nl-informal', 'Schrijf je in voor de voorverkoop', 'Voorverkoop voor ingeschrevenen loopt'),
    ('nl', 'Schrijf u in voor de voorverkoop', 'Voorverkoop voor ingeschrevenen loopt'),
])
def test_blocks_in_dutch(client, event, ticket, locale, signup, notice):
    event.settings.locales = ['en', locale]
    client.cookies['pretix_language'] = locale
    set_phase(event, 'signup')
    assert shop_page(client, event).select_one('#preregistration-signup h2').get_text(strip=True) == signup
    set_phase(event, 'headstart')
    assert notice in shop_page(client, event).select_one('#preregistration-notice').get_text(' ', strip=True)
