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
from django.utils import translation
from django_scopes import scopes_disabled

from pretix.base.models import SalesChannel
from pretix.plugins.preregistration.checks import problems
from pretix.plugins.preregistration.pass_ import send_links

from .conftest import SALE_START
from .test_pass import LINKS_AT, set_up, sign_up
from .test_settings import url

# Before the link time.
NOW = LINKS_AT - timedelta(days=1)


@pytest.fixture
def ready(event):
    """An event whose links can buy: two days before the sale, links for 24 hours."""
    quota = set_up(event)
    event.settings.preregistration_uses = 2
    event.settings.preregistration_hours = 24
    event.settings.preregistration_reserve = 10
    return quota


@pytest.fixture
def item(ready):
    with scopes_disabled():
        return ready.items.get()


def found(event, now_dt=NOW):
    with translation.override('en'), scopes_disabled():
        return [str(p) for p in problems(event, now_dt)]


@pytest.mark.django_db
def test_a_ready_event_has_no_problems(event, ready):
    assert LINKS_AT + timedelta(hours=24) <= SALE_START
    assert found(event) == []


@pytest.mark.django_db
def test_an_event_that_is_not_live(event, ready):
    event.live = False
    event.save()
    assert found(event) == ['The shop is not live, so the links cannot buy.']


@pytest.mark.django_db
def test_a_product_on_sale_only_after_the_link_time(event, item):
    item.available_from = LINKS_AT + timedelta(hours=1)
    item.save()
    assert found(event) == ['"Regular ticket" is not on sale at the link time.']


@pytest.mark.django_db
def test_a_product_no_longer_on_sale_at_the_link_time(event, item):
    item.available_until = LINKS_AT - timedelta(hours=1)
    item.save()
    assert found(event) == ['"Regular ticket" is not on sale at the link time.']


@pytest.mark.django_db
def test_an_inactive_product(event, item):
    item.active = False
    item.save()
    assert found(event) == ['"Regular ticket" is not on sale at the link time.']


@pytest.mark.django_db
def test_a_product_on_sale_from_the_link_time(event, item):
    item.available_from = LINKS_AT
    item.save()
    assert found(event) == []


@pytest.mark.django_db
def test_a_product_not_in_the_web_shop(event, item):
    with scopes_disabled():
        web = SalesChannel.objects.get(organizer=event.organizer, identifier='web')
        other = event.organizer.sales_channels.create(identifier='boxoffice', label='Box office', type='api')
        item.all_sales_channels = False
        item.save()
        item.limit_sales_channels.set([other])
    assert found(event) == ['"Regular ticket" is not sold in the online shop.']
    with scopes_disabled():
        item.limit_sales_channels.add(web)
    assert found(event) == []


@pytest.mark.django_db
def test_more_tickets_per_link_than_an_order_may_hold(event, ready):
    event.settings.max_items_per_order = 1
    assert found(event) == ['A link buys up to 2 tickets, but an order holds at most 1.']


@pytest.mark.django_db
def test_more_tickets_per_link_than_a_product_allows(event, item):
    item.max_per_order = 1
    item.save()
    assert found(event) == ['A link buys up to 2 tickets, but an order holds at most 1 of "Regular ticket".']


@pytest.mark.django_db
def test_a_cap_above_the_quota_size(event, ready):
    ready.size = 5
    ready.save()
    assert found(event) == ['Up to 10 links hold tickets, but the quota holds 5.']


@pytest.mark.django_db
def test_an_unlimited_quota_takes_any_cap(event, ready):
    ready.size = None
    ready.save()
    assert found(event) == []


@pytest.mark.django_db
def test_a_link_time_in_the_past(event, ready):
    assert found(event, LINKS_AT + timedelta(minutes=1)) == [
        'The link time has passed: sign-up is closed, and the links go out at the next run.']


@pytest.mark.django_db
def test_a_past_link_time_after_the_links_went_out(event, ready):
    sign_up(event, 'a@example.org')
    assert send_links(event, LINKS_AT + timedelta(minutes=1)) == 1
    assert found(event, LINKS_AT + timedelta(minutes=2)) == []


@pytest.mark.django_db
def test_links_valid_past_the_sale_start(event, ready):
    event.settings.preregistration_hours = 49
    assert found(event) == [
        'The links are valid for 49 hours, past the sale start, which releases the tickets they hold.']


@pytest.mark.django_db
def test_nothing_after_the_sale_start(event, ready):
    event.live = False
    event.save()
    assert found(event, SALE_START) == []


@pytest.mark.django_db
def test_nothing_without_a_quota(event):
    event.live = False
    event.save()
    assert found(event) == []


@pytest.mark.django_db
def test_the_settings_page_shows_the_problems(logged_in_client, event, ready):
    event.live = False
    event.save()
    soup = BeautifulSoup(logged_in_client.get(url(event)).content.decode(), 'html.parser')
    warning = soup.select_one('.alert-warning')
    assert warning is not None
    assert 'The shop is not live, so the links cannot buy.' in warning.get_text()


@pytest.mark.django_db
def test_the_settings_page_of_a_ready_event_shows_none(logged_in_client, event, ready):
    soup = BeautifulSoup(logged_in_client.get(url(event)).content.decode(), 'html.parser')
    assert soup.select_one('.alert-warning') is None
