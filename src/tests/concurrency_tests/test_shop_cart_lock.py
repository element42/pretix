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
One cart, two tasks at once, on PostgreSQL: the cart's checkout session is
locked by whoever changes or orders the cart.
"""
import threading
from datetime import timedelta

import pytest
from django.db import connection
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import CartPosition, Order
from pretix.base.services import cart, orders

CART = 'one-cart@session'


def result_of(task, **kwargs):
    """Runs the task here. Not .get(), which Celery refuses while a task runs in another thread."""
    result = task.apply(kwargs=kwargs)
    if result.failed():
        raise result.result
    return result.result


def set_quantity(event, item, count):
    result_of(cart.set_cart_quantities, event=event.pk, cart_id=CART, items=[
        {'item': item.pk, 'variation': None, 'count': count, 'price': '', 'voucher': None, 'subevent': None},
    ])


def together(monkeypatch, target, name, run):
    """Runs `run` on two connections, which both reach `target.name` before either goes on."""
    barrier = threading.Barrier(2, timeout=15)
    original = getattr(target, name)
    passed = threading.local()

    def meet(*args, **kwargs):
        if not getattr(passed, 'once', False):
            passed.once = True
            barrier.wait()
        return original(*args, **kwargs)

    monkeypatch.setattr(target, name, meet)
    results, errors = [], []

    def work():
        try:
            results.append(run())
        except Exception as e:
            errors.append(e)
        finally:
            connection.close()

    threads = [threading.Thread(target=work) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not any(t.is_alive() for t in threads), 'a task did not finish'
    assert errors == []
    return results


@pytest.mark.django_db(transaction=True)
def test_the_same_quantity_set_twice_at_once_is_set_once(event, item, quota, monkeypatch):
    # Both have planned "0 in the cart, add 2" when they come to change it.
    together(monkeypatch, cart.CartManager, '_perform_operations', lambda: set_quantity(event, item, 2))
    with scopes_disabled():
        assert CartPosition.objects.filter(event=event, cart_id=CART).count() == 2


@pytest.mark.django_db(transaction=True)
def test_a_cart_ordered_twice_at_once_is_one_order(event, item, quota, monkeypatch):
    set_quantity(event, item, 1)
    with scopes_disabled():
        [position] = CartPosition.objects.filter(cart_id=CART)
        assert position.expires > now() + timedelta(minutes=5)

    def run():
        return result_of(
            orders.perform_order, event=event.pk, payments=[], positions=[position.pk], email='ann@example.org',
            locale='en', shown_total='0.00', cart_id=CART,
        )['order_id']

    # Both are past the checks before the transaction when they start to order.
    first, second = together(monkeypatch, orders, 'time_machine_now', run)
    assert first == second
    with scopes_disabled():
        assert Order.objects.count() == 1
        assert not CartPosition.objects.filter(cart_id=CART).exists()
