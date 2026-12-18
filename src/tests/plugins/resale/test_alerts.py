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
# <https://www.gnu.org/licenses/>.
#
"""Resale alerts: the form on the resale page, the emails, the stop link."""
import json
from datetime import timedelta
from decimal import Decimal

import pytest
from bs4 import BeautifulSoup
from django.core import mail as djmail
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import Event, Order, OrderPosition, Organizer
from pretix.plugins.resale import views
from pretix.plugins.resale.channels import ensure_channel
from pretix.plugins.resale.models import ResaleAlert
from pretix.plugins.resale.services.offers import notify_alerts, offer

PLUGINS = 'pretix.plugins.resale,pretix.plugins.banktransfer'
PAGE = '/dummy/dummy/resale/'
VISITOR = '93.184.216.34'


@pytest.fixture(autouse=True)
def no_scope():
    with scopes_disabled():
        yield


@pytest.fixture
def event():
    organizer = Organizer.objects.create(name='Dummy', slug='dummy', plugins='pretix.plugins.banktransfer')
    event = Event.objects.create(
        organizer=organizer, name='Dummy', slug='dummy', live=True, plugins=PLUGINS,
        date_from=now() + timedelta(days=30), presale_start=now() - timedelta(days=1),
    )
    ensure_channel(organizer)
    event.settings.set('timezone', 'UTC')
    event.settings.resale_enabled = True
    return event


def make_product(event, name, resale_name):
    ticket = event.items.create(name=name, default_price=Decimal('19.50'), admission=True)
    event.quotas.create(name=name, size=10).items.add(ticket)
    channel = event.organizer.sales_channels.get(identifier='resale')
    item = event.items.create(name=resale_name, default_price=Decimal('19.50'), admission=True,
                              all_sales_channels=False)
    item.limit_sales_channels.add(channel)
    event.quotas.create(name=resale_name, size=0).items.add(item)
    return ticket, item


@pytest.fixture
def beats(event):
    ticket, item = make_product(event, 'Beats', 'Beats (resale)')
    event.settings.resale_map = json.dumps({str(ticket.pk): item.pk})
    return ticket, item


@pytest.fixture
def two(event):
    """Two resale products: Beats and Bass."""
    t1, i1 = make_product(event, 'Beats', 'Beats (resale)')
    t2, i2 = make_product(event, 'Bass', 'Bass (resale)')
    event.settings.resale_map = json.dumps({str(t1.pk): i1.pk, str(t2.pk): i2.pk})
    return (t1, i1), (t2, i2)


def make_offer(event, ticket, code='SELL1', email='seller@example.org'):
    order = Order.objects.create(
        code=code, event=event, email=email, status=Order.STATUS_PAID, datetime=now(),
        expires=now() + timedelta(days=10), total=Decimal('19.50'), locale='en',
        sales_channel=event.organizer.sales_channels.get(identifier='web'),
    )
    return OrderPosition.objects.create(order=order, item=ticket, price=Decimal('19.50'))


def soup(response):
    return BeautifulSoup(response.content, 'lxml')


def form_of(response):
    return soup(response).find('form', attrs={'id': 'resale-alert'})


def alert(event, email, items, locale='en'):
    a = ResaleAlert.objects.create(event=event, email=email, locale=locale)
    a.items.add(*items)
    return a


def mails_to(address):
    return [m for m in djmail.outbox if address in m.to]


@pytest.mark.django_db
def test_form_only_while_a_product_has_nothing_free(client, event, beats):
    ticket, item = beats
    assert form_of(client.get(PAGE)) is not None
    make_offer(event, ticket)
    offer(OrderPosition.objects.get())
    assert form_of(client.get(PAGE)) is None


@pytest.mark.django_db
def test_form_lists_every_resale_product_ticking_the_unavailable(client, event, two):
    (t1, i1), (t2, i2) = two
    offer(make_offer(event, t2))
    boxes = {b['value']: b for b in form_of(client.get(PAGE)).find_all('input', attrs={'type': 'checkbox'})}
    assert set(boxes) == {str(i1.pk), str(i2.pk)}
    assert boxes[str(i1.pk)].has_attr('checked')
    assert not boxes[str(i2.pk)].has_attr('checked')
    text = form_of(client.get(PAGE)).get_text(' ', strip=True)
    assert 'Beats (resale)' in text and 'Bass (resale)' in text


@pytest.mark.django_db
def test_form_requires_one_product(client, event, beats):
    r = client.post(PAGE, {'email': 'ann@example.org'}, REMOTE_ADDR=VISITOR)
    assert r.status_code == 200
    assert 'Choose at least one ticket.' in r.content.decode()
    assert not ResaleAlert.objects.exists()
    assert djmail.outbox == []


@pytest.mark.django_db
def test_same_address_twice_adds_products_to_one_alert(client, event, two):
    (t1, i1), (t2, i2) = two
    client.post(PAGE, {'email': 'Ann@Example.org', 'items': [i1.pk]}, REMOTE_ADDR=VISITOR)
    client.post(PAGE, {'email': 'ann@example.org', 'items': [i2.pk]}, REMOTE_ADDR=VISITOR)
    [a] = ResaleAlert.objects.all()
    assert a.email == 'ann@example.org'
    assert set(a.items.all()) == {i1, i2}


@pytest.mark.django_db
def test_alert_set_email_has_the_stop_link(client, event, beats):
    ticket, item = beats
    djmail.outbox = []
    client.post(PAGE, {'email': 'ann@example.org', 'items': [item.pk]}, REMOTE_ADDR=VISITOR)
    [m] = mails_to('ann@example.org')
    a = ResaleAlert.objects.get()
    assert '/dummy/dummy/resale/stop/%s/' % a.token in m.body
    assert 'Beats (resale)' in m.body
    assert '{' not in m.body


@pytest.mark.django_db
def test_second_alert_set_email_names_all_products(client, event, two):
    (t1, i1), (t2, i2) = two
    djmail.outbox = []
    client.post(PAGE, {'email': 'ann@example.org', 'items': [i1.pk]}, REMOTE_ADDR=VISITOR)
    client.post(PAGE, {'email': 'ann@example.org', 'items': [i2.pk]}, REMOTE_ADDR=VISITOR)
    first, second = mails_to('ann@example.org')
    assert 'Bass' not in first.body
    assert 'Beats (resale)' in second.body and 'Bass (resale)' in second.body


def run_offer(event, ticket, django_capture_on_commit_callbacks, **kwargs):
    djmail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        offer(make_offer(event, ticket, **kwargs))


@pytest.mark.django_db
def test_offer_emails_only_alerts_for_that_product(event, two, django_capture_on_commit_callbacks):
    (t1, i1), (t2, i2) = two
    alert(event, 'beats@example.org', [i1])
    alert(event, 'bass@example.org', [i2])
    run_offer(event, t1, django_capture_on_commit_callbacks)
    [m] = mails_to('beats@example.org')
    assert mails_to('bass@example.org') == []
    assert 'Beats (resale)' in m.body
    assert 'http://' in m.body and '/dummy/dummy/resale/' in m.body
    assert '/resale/stop/' in m.body


@pytest.mark.django_db
def test_offer_emails_each_alert_in_its_locale(event, beats, django_capture_on_commit_callbacks):
    ticket, item = beats
    item.name = {'en': 'Beats (resale)', 'de': 'Takte (Weiterverkauf)'}
    item.save()
    event.settings.locales = ['en', 'de']
    alert(event, 'en@example.org', [item], locale='en')
    alert(event, 'de@example.org', [item], locale='de')
    run_offer(event, ticket, django_capture_on_commit_callbacks)
    [en] = mails_to('en@example.org')
    [de] = mails_to('de@example.org')
    assert 'Beats (resale)' in en.body and 'Takte' not in en.body
    assert 'Takte (Weiterverkauf)' in de.body


@pytest.mark.django_db
def test_seller_is_not_alerted_about_their_own_offer(event, beats, django_capture_on_commit_callbacks):
    ticket, item = beats
    alert(event, 'seller@example.org', [item])
    alert(event, 'other@example.org', [item])
    run_offer(event, ticket, django_capture_on_commit_callbacks, email='Seller@Example.org')
    assert [m for m in mails_to('seller@example.org') if 'A ticket for' in m.subject] == []
    assert len(mails_to('other@example.org')) == 1


@pytest.mark.django_db
def test_notify_deletes_alerts_without_products(event, beats):
    ticket, item = beats
    alert(event, 'gone@example.org', [])
    notify_alerts.apply(args=(event.pk, item.pk, None))
    assert not ResaleAlert.objects.exists()


@pytest.mark.django_db
def test_stop_link_get_deletes_nothing(client, event, beats):
    a = alert(event, 'ann@example.org', [beats[1]])
    r = client.get('/dummy/dummy/resale/stop/%s/' % a.token)
    assert r.status_code == 200
    assert soup(r).find('form', attrs={'method': 'post'}) is not None
    assert ResaleAlert.objects.count() == 1


@pytest.mark.django_db
def test_stop_post_deletes_the_alert(client, event, beats):
    a = alert(event, 'ann@example.org', [beats[1]])
    keep = alert(event, 'bob@example.org', [beats[1]])
    r = client.post('/dummy/dummy/resale/stop/%s/' % a.token)
    assert r.status_code == 200
    assert list(ResaleAlert.objects.all()) == [keep]
    assert client.get('/dummy/dummy/resale/stop/%s/' % a.token).status_code == 404


@pytest.mark.django_db
def test_honeypot_and_the_rate_limit_asked_for_five_per_hour(client, event, beats, monkeypatch):
    item = beats[1]
    djmail.outbox = []
    r = client.post(PAGE, {'email': 'bot@example.org', 'items': [item.pk], 'website': 'x'}, REMOTE_ADDR=VISITOR)
    assert r.status_code == 302
    assert not ResaleAlert.objects.exists() and djmail.outbox == []
    calls = []

    def limited(key, *parameters, **kwargs):
        calls.append((key, parameters, kwargs))
        return True

    monkeypatch.setattr(views, 'rate_limit', limited)
    r = client.post(PAGE, {'email': 'ann@example.org', 'items': [item.pk]}, REMOTE_ADDR=VISITOR)
    assert r.status_code == 302
    assert not ResaleAlert.objects.exists() and djmail.outbox == []
    [(key, parameters, kwargs)] = calls
    assert (key, parameters) == ('resale_alert', (event.pk, VISITOR))
    assert (kwargs['max_num'], kwargs['expire_time']) == (5, 3600)


@pytest.mark.django_db
def test_no_alert_form_outside_the_window(client, event, beats, django_capture_on_commit_callbacks):
    ticket, item = beats
    a = alert(event, 'ann@example.org', [item])
    event.settings.resale_ends = now() - timedelta(hours=1)
    event.settings.resale_starts = now() - timedelta(days=2)
    r = client.get(PAGE)
    assert 'Resale is closed.' in r.content.decode()
    assert form_of(r) is None
    r = client.post(PAGE, {'email': 'bob@example.org', 'items': [item.pk]}, REMOTE_ADDR=VISITOR)
    assert ResaleAlert.objects.filter(email='bob@example.org').count() == 0
    djmail.outbox = []
    notify_alerts.apply(args=(event.pk, item.pk, None))
    assert djmail.outbox == []
    assert ResaleAlert.objects.filter(pk=a.pk).exists()


@pytest.mark.django_db
def test_an_address_pretix_cannot_tell_is_not_limited(client, event, beats, monkeypatch):
    calls = []
    monkeypatch.setattr(views, 'rate_limit', lambda *a, **k: calls.append(a) or True)
    monkeypatch.setattr(views, 'client_network', lambda request: None)
    client.post(PAGE, {'email': 'ann@example.org', 'items': [beats[1].pk]}, REMOTE_ADDR=VISITOR)
    assert calls == []
    assert ResaleAlert.objects.count() == 1


@pytest.mark.django_db
def test_bad_email_error_renders_at_the_field(client, event, beats):
    r = client.post(PAGE, {'email': 'nonsense', 'items': [beats[1].pk]}, REMOTE_ADDR=VISITOR)
    assert r.status_code == 200
    html = form_of(r)
    field = html.find('input', attrs={'name': 'email'})
    assert field['value'] == 'nonsense'
    group = field.find_parent('div', class_='form-group')
    assert 'has-error' in group['class']
    assert 'Enter a valid email address' in group.select_one('p.help-block.field-error').get_text()
    assert not html.select('.alert-danger')
    assert not ResaleAlert.objects.exists()


@pytest.mark.django_db
def test_missing_product_error_renders_at_the_checkboxes(client, event, beats):
    r = client.post(PAGE, {'email': 'ann@example.org'}, REMOTE_ADDR=VISITOR)
    fieldset = form_of(r).find('fieldset')
    assert 'Choose at least one ticket.' in fieldset.get_text()


@pytest.mark.django_db
def test_an_unlisted_product_has_its_own_error(client, event, beats):
    other = event.items.create(name='Other', default_price=Decimal('5.00'))
    r = client.post(PAGE, {'email': 'ann@example.org', 'items': [other.pk]}, REMOTE_ADDR=VISITOR)
    assert 'This ticket is no longer available.' in r.content.decode()
    assert 'Choose at least one ticket.' not in r.content.decode()
    assert not ResaleAlert.objects.exists()


@pytest.mark.django_db
def test_post_is_refused_while_every_product_has_a_free_place(client, event, beats):
    ticket, item = beats
    offer(make_offer(event, ticket))
    djmail.outbox = []
    r = client.post(PAGE, {'email': 'ann@example.org', 'items': [item.pk]}, REMOTE_ADDR=VISITOR)
    assert r.status_code == 302
    assert not ResaleAlert.objects.exists()
    assert djmail.outbox == []

