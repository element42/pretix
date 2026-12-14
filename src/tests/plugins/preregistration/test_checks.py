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
NOT_LIVE = 'The shop is not live, so the links are not sent.'
PASSED = 'The link time has passed, so sign-up is closed.'
NOT_ON_SALE = '"Regular ticket" is not on sale when the links go out.'
GOES_OFF = '"Regular ticket" goes off sale while the links are valid.'
NOT_ONLINE = '"Regular ticket" is not sold in the online shop.'
NO_VARIATION = ('"Regular ticket" has no variation in the quota that is on sale in the online shop when '
                'the links go out.')
NOT_TOP_LEVEL = '"Regular ticket" is sold only as an add-on or in a bundle, so the links cannot buy it.'


@pytest.fixture
def ready(event):
    """An event whose links can buy: two days before the sale, links for 24
    hours, 2 tickets each, holding up to 10."""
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


def change(obj, **fields):
    for name, value in fields.items():
        setattr(obj, name, value)
    obj.save()


@pytest.mark.django_db
def test_a_ready_event_has_no_problems(event, ready):
    assert found(event) == []


# The event


@pytest.mark.django_db
def test_an_event_that_is_not_live(event, ready):
    change(event, live=False)
    assert found(event) == [NOT_LIVE]


@pytest.mark.django_db
def test_nothing_after_the_sale_start(event, ready):
    change(event, live=False)
    assert found(event, SALE_START) == []


@pytest.mark.django_db
def test_nothing_without_a_quota(event):
    change(event, live=False)
    assert found(event) == []


@pytest.mark.django_db
def test_nothing_without_a_sale_start(event, ready):
    change(event, live=False, presale_start=None)
    assert found(event) == []


@pytest.mark.django_db
def test_nothing_for_an_event_series(event, ready):
    change(event, live=False, has_subevents=True)
    assert found(event) == []


@pytest.mark.django_db
def test_problems_show_with_preregistration_off(event, ready):
    # Setting up before switching it on.
    event.settings.preregistration_enabled = False
    change(event, live=False)
    assert found(event) == [NOT_LIVE]


# The link time


@pytest.mark.django_db
def test_a_link_time_in_the_past(event, ready):
    assert found(event, LINKS_AT + timedelta(minutes=1)) == [PASSED]


@pytest.mark.django_db
def test_a_past_link_time_with_preregistration_off(event, ready):
    event.settings.preregistration_enabled = False
    assert found(event, LINKS_AT + timedelta(minutes=1)) == []


@pytest.mark.django_db
def test_a_past_link_time_after_the_links_went_out(event, ready):
    sign_up(event, 'a@example.org')
    assert send_links(event, LINKS_AT + timedelta(minutes=1)) == 1
    assert found(event, LINKS_AT + timedelta(minutes=2)) == []


# The products


@pytest.mark.django_db
def test_a_product_on_sale_only_after_the_link_time(event, item):
    change(item, available_from=LINKS_AT + timedelta(hours=1))
    assert found(event) == [NOT_ON_SALE]


@pytest.mark.django_db
def test_a_product_on_sale_from_the_link_time(event, item):
    change(item, available_from=LINKS_AT)
    assert found(event) == []


@pytest.mark.django_db
def test_a_product_no_longer_on_sale_at_the_link_time(event, item):
    change(item, available_until=LINKS_AT - timedelta(hours=1))
    assert found(event) == [NOT_ON_SALE]


@pytest.mark.django_db
def test_an_inactive_product(event, item):
    change(item, active=False)
    assert found(event) == [NOT_ON_SALE]


@pytest.mark.django_db
def test_a_product_going_off_sale_while_the_links_are_valid(event, item):
    change(item, available_until=LINKS_AT + timedelta(hours=1))
    assert found(event) == [GOES_OFF]
    change(item, available_until=LINKS_AT)   # until is inclusive: on sale then, off after
    assert found(event) == [GOES_OFF]


@pytest.mark.django_db
def test_a_product_on_sale_until_the_links_end(event, item):
    change(item, available_until=LINKS_AT + timedelta(hours=24))
    assert found(event) == []


@pytest.mark.django_db
def test_a_product_going_off_sale_after_the_sale_start(event, item):
    # Its links' hours go past the sale start, but from then on the public
    # sale counts, not the links.
    event.settings.preregistration_hours = 49
    event.settings.preregistration_reserve = 0
    change(item, available_until=SALE_START + timedelta(minutes=30))
    assert found(event) == []


@pytest.mark.django_db
def test_after_the_link_time_a_product_is_checked_now(event, item):
    # The links go out at the next run, when the product is on sale.
    change(item, available_from=LINKS_AT + timedelta(hours=1))
    assert found(event, LINKS_AT + timedelta(hours=2)) == [PASSED]


@pytest.mark.django_db
def test_a_sale_start_moved_before_the_link_time(event, item):
    # The links go out at the sale start then, an hour before the link time.
    change(event, presale_start=LINKS_AT - timedelta(hours=1))
    event.settings.preregistration_reserve = 0
    change(item, available_from=LINKS_AT - timedelta(minutes=30))
    assert found(event) == [NOT_ON_SALE]


@pytest.mark.django_db
def test_a_product_not_in_the_web_shop(event, item):
    with scopes_disabled():
        web = SalesChannel.objects.get(organizer=event.organizer, identifier='web')
        other = event.organizer.sales_channels.create(identifier='boxoffice', label='Box office', type='api')
        change(item, all_sales_channels=False)
        item.limit_sales_channels.set([other])
    assert found(event) == [NOT_ONLINE]
    with scopes_disabled():
        item.limit_sales_channels.add(web)
    assert found(event) == []


@pytest.fixture
def variation(ready, item):
    with scopes_disabled():
        variation = item.variations.create(value='Early')
        ready.variations.add(variation)
        return variation


@pytest.mark.django_db
def test_a_variation_in_the_quota_on_sale(event, variation):
    assert found(event) == []


@pytest.mark.django_db
def test_the_only_variation_inactive(event, variation):
    change(variation, active=False)
    assert found(event) == [NO_VARIATION]


@pytest.mark.django_db
def test_the_only_variation_not_on_sale_at_the_link_time(event, variation):
    change(variation, available_from=LINKS_AT + timedelta(hours=1))
    assert found(event) == [NO_VARIATION]


@pytest.mark.django_db
def test_the_only_variation_not_in_the_web_shop(event, variation):
    with scopes_disabled():
        other = event.organizer.sales_channels.create(identifier='boxoffice', label='Box office', type='api')
        change(variation, all_sales_channels=False)
        variation.limit_sales_channels.set([other])
    assert found(event) == [NO_VARIATION]


@pytest.mark.django_db
def test_the_only_variation_not_in_the_quota(event, ready, variation):
    with scopes_disabled():
        ready.variations.remove(variation)
    assert found(event) == [NO_VARIATION]


@pytest.mark.django_db
def test_one_variation_that_can_buy_is_enough(event, ready, item, variation):
    with scopes_disabled():
        ready.variations.add(item.variations.create(value='Late', active=False))
    assert found(event) == []


@pytest.mark.django_db
def test_an_add_on_product(event, item):
    with scopes_disabled():
        change(item, category=event.categories.create(name='Extras', is_addon=True))
    assert found(event) == [NOT_TOP_LEVEL]


@pytest.mark.django_db
def test_a_bundled_only_product(event, item):
    change(item, require_bundling=True)
    assert found(event) == [NOT_TOP_LEVEL]


@pytest.mark.django_db
def test_a_product_with_a_minimum_above_the_link(event, item):
    change(item, min_per_order=3)
    assert found(event) == ['An order holds at least 3 of "Regular ticket", more than the 2 a link buys.']
    change(item, min_per_order=2)
    assert found(event) == []


# Tickets per link


@pytest.mark.django_db
def test_more_tickets_per_link_than_an_order_may_hold(event, ready):
    event.settings.max_items_per_order = 1
    assert found(event) == ['A link buys up to 2 tickets, but an order holds at most 1.']
    event.settings.max_items_per_order = 2
    assert found(event) == []


@pytest.mark.django_db
def test_the_instances_order_size_counts_too(event, ready, settings):
    settings.PRETIX_MAX_ORDER_SIZE = 1
    assert found(event) == ['A link buys up to 2 tickets, but an order holds at most 1.']


@pytest.mark.django_db
def test_more_tickets_per_link_than_a_product_allows(event, item):
    change(item, max_per_order=1)
    assert found(event) == ['A link buys up to 2 tickets, but an order holds at most 1 of "Regular ticket".']
    change(item, max_per_order=2)
    assert found(event) == []


@pytest.mark.django_db
def test_a_product_maximum_of_zero_is_no_limit(event, item):
    change(item, max_per_order=0)
    assert found(event) == []


# The cap


@pytest.mark.django_db
def test_a_cap_above_the_quota_size(event, ready):
    change(ready, size=5)
    assert found(event) == ['The links hold up to 10 tickets in all, but the quota holds 5.']
    change(ready, size=10)
    assert found(event) == []


@pytest.mark.django_db
def test_an_unlimited_quota_takes_any_cap(event, ready):
    change(ready, size=None)
    assert found(event) == []


@pytest.mark.django_db
def test_a_cap_below_one_link(event, ready):
    event.settings.preregistration_reserve = 1
    assert found(event) == [
        'The links hold up to 1 ticket in all, fewer than one link buys, so no link holds any.']
    event.settings.preregistration_reserve = 0
    assert found(event) == []


@pytest.mark.django_db
def test_singular_cap_above_an_empty_quota(event, ready):
    event.settings.preregistration_uses = 1
    event.settings.preregistration_reserve = 1
    change(ready, size=0)
    assert found(event) == ['The links hold up to 1 ticket in all, but the quota holds 0.']


# The links' hours


@pytest.mark.django_db
def test_links_valid_until_the_sale_start(event, ready):
    event.settings.preregistration_hours = 48
    assert found(event) == []


@pytest.mark.django_db
def test_links_valid_past_the_sale_start(event, ready):
    event.settings.preregistration_hours = 49
    assert found(event) == [
        'The links are valid for 49 hours, past the sale start, which releases the tickets they hold.']


@pytest.mark.django_db
def test_links_valid_for_one_hour_past_the_sale_start(event, ready):
    event.settings.preregistration_links_at = SALE_START - timedelta(minutes=30)
    event.settings.preregistration_hours = 1
    assert found(event) == [
        'The links are valid for 1 hour, past the sale start, which releases the tickets they hold.']


@pytest.mark.django_db
def test_links_past_the_sale_start_holding_nothing(event, ready):
    event.settings.preregistration_hours = 49
    event.settings.preregistration_reserve = 0
    assert found(event) == []


# Together, and on the page


@pytest.mark.django_db
def test_several_problems_in_order(event, ready, item):
    change(event, live=False)
    change(item, active=False)
    change(ready, size=5)
    assert found(event) == [NOT_LIVE, NOT_ON_SALE, 'The links hold up to 10 tickets in all, but the quota holds 5.']


@pytest.mark.django_db
def test_the_settings_page_shows_the_problems(logged_in_client, event, item):
    change(event, live=False)
    change(item, name='<b>Regular</b>', active=False)
    soup = BeautifulSoup(logged_in_client.get(url(event)).content.decode(), 'html.parser')
    warning = soup.select_one('.alert-warning')
    assert warning is not None
    assert [li.get_text() for li in warning.select('li')] == [
        NOT_LIVE, '"<b>Regular</b>" is not on sale when the links go out.']
    assert warning.select('b') == []   # the name is escaped


@pytest.mark.django_db
def test_the_settings_page_of_a_ready_event_shows_none(logged_in_client, event, ready):
    soup = BeautifulSoup(logged_in_client.get(url(event)).content.decode(), 'html.parser')
    assert soup.select_one('.alert-warning') is None
