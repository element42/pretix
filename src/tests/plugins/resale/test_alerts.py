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
import time
from datetime import timedelta
from decimal import Decimal
from unittest import mock

import pytest
from bs4 import BeautifulSoup
from django.core import mail as djmail
from django.core.signing import TimestampSigner
from django.db import DatabaseError
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import Event, Order, OrderPosition, Organizer
from pretix.base.signals import periodic_task
from pretix.plugins.resale import (
    forms as resale_forms, signals as resale_signals, views,
)
from pretix.plugins.resale.channels import ensure_channel
from pretix.plugins.resale.models import ResaleAlert, ResaleAlertNotice
from pretix.plugins.resale.services import offers
from pretix.plugins.resale.services.offers import (
    notify_alerts, offer, withdraw,
)

PLUGINS = 'pretix.plugins.resale,pretix.plugins.banktransfer'
ALERTED = 'pretix.plugins.resale.alerted'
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


def stamp(age=10):
    """The alert form's own time stamp, signed `age` seconds ago."""
    with mock.patch.object(resale_forms, '_now', return_value=time.time() - age):
        return resale_forms.new_stamp()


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
    r = client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org'}, REMOTE_ADDR=VISITOR)
    assert r.status_code == 200
    assert 'Choose at least one ticket.' in r.content.decode()
    assert not ResaleAlert.objects.exists()
    assert djmail.outbox == []


@pytest.mark.django_db
def test_same_address_twice_adds_products_to_one_alert(client, event, two):
    (t1, i1), (t2, i2) = two
    client.post(PAGE, {'started': stamp(), 'email': 'Ann@Example.org', 'items': [i1.pk]}, REMOTE_ADDR=VISITOR)
    client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org', 'items': [i2.pk]}, REMOTE_ADDR=VISITOR)
    [a] = ResaleAlert.objects.all()
    assert a.email == 'ann@example.org'
    assert set(a.items.all()) == {i1, i2}


@pytest.mark.django_db
def test_alert_set_email_has_the_stop_link(client, event, beats):
    ticket, item = beats
    djmail.outbox = []
    client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org', 'items': [item.pk]}, REMOTE_ADDR=VISITOR)
    [m] = mails_to('ann@example.org')
    a = ResaleAlert.objects.get()
    assert '/dummy/dummy/resale/stop/%s/' % a.token in m.body
    assert 'Beats (resale)' in m.body
    assert '{' not in m.body


@pytest.mark.django_db
def test_second_alert_set_email_names_all_products(client, event, two):
    (t1, i1), (t2, i2) = two
    djmail.outbox = []
    client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org', 'items': [i1.pk]}, REMOTE_ADDR=VISITOR)
    client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org', 'items': [i2.pk]}, REMOTE_ADDR=VISITOR)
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
def test_offering_a_ticket_again_within_a_day_alerts_nobody(event, beats, django_capture_on_commit_callbacks):
    ticket, item = beats
    alert(event, 'ann@example.org', [item])
    position = make_offer(event, ticket)
    for _n in range(3):
        with django_capture_on_commit_callbacks(execute=True):
            o = offer(position)
        withdraw(o)
    assert len(mails_to('ann@example.org')) == 1
    # Another ticket is news, and so is this one a day after its mailing,
    # though it was offered silently since.
    with django_capture_on_commit_callbacks(execute=True):
        offer(make_offer(event, ticket, code='SELL2'))
    assert len(mails_to('ann@example.org')) == 2
    ResaleAlertNotice.objects.filter(position=position).update(sent=now() - timedelta(hours=25))
    with django_capture_on_commit_callbacks(execute=True):
        offer(position)
    assert len(mails_to('ann@example.org')) == 3
    assert position.order.all_logentries().filter(action_type=ALERTED).count() == 2


@pytest.mark.django_db
def test_only_an_offer_still_open_when_the_worker_runs_is_mailed_once(event, beats,
                                                                      django_capture_on_commit_callbacks):
    """Queued up behind a busy worker, each offer's task looks for itself."""
    ticket, item = beats
    alert(event, 'ann@example.org', [item])
    position = make_offer(event, ticket)
    with django_capture_on_commit_callbacks(execute=True):
        for _n in range(3):
            withdraw(offer(position))
    assert mails_to('ann@example.org') == []
    with django_capture_on_commit_callbacks(execute=True):
        for _n in range(3):
            withdraw(offer(position))
        offer(position)
    assert len(mails_to('ann@example.org')) == 1


@pytest.mark.django_db
def test_a_ticket_offered_as_another_product_alerts_those_waiting_for_it(event, two,
                                                                         django_capture_on_commit_callbacks):
    (beats_ticket, beats_item), (bass_ticket, bass_item) = two
    alert(event, 'beats@example.org', [beats_item])
    alert(event, 'bass@example.org', [bass_item])
    position = make_offer(event, beats_ticket)
    for ticket in (beats_ticket, bass_ticket, beats_ticket, bass_ticket):
        OrderPosition.objects.filter(pk=position.pk).update(item=ticket)
        with django_capture_on_commit_callbacks(execute=True):
            o = offer(OrderPosition.objects.get(pk=position.pk))
        withdraw(o)
    # Each product's alerts once: the pause holds per product.
    assert len(mails_to('beats@example.org')) == 1
    assert len(mails_to('bass@example.org')) == 1


@pytest.mark.django_db
def test_an_offer_nobody_waited_for_starts_no_pause(event, beats, django_capture_on_commit_callbacks):
    ticket, item = beats
    alert(event, 'seller@example.org', [item])
    position = make_offer(event, ticket)
    with django_capture_on_commit_callbacks(execute=True):
        o = offer(position)
    withdraw(o)
    assert not position.order.all_logentries().filter(action_type=ALERTED).exists()
    alert(event, 'ann@example.org', [item])
    with django_capture_on_commit_callbacks(execute=True):
        offer(position)
    assert len(mails_to('ann@example.org')) == 1


@pytest.mark.django_db
def test_notify_deletes_alerts_without_products(event, beats):
    ticket, item = beats
    alert(event, 'gone@example.org', [])
    position = make_offer(event, ticket)
    offer(position)
    notify_alerts.apply(args=(event.pk, item.pk, position.order_id, position.pk), throw=True)
    assert not ResaleAlert.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize('plugins', [PLUGINS, 'pretix.plugins.banktransfer'])
def test_periodic_run_deletes_the_alerts_of_an_ended_event(event, beats, plugins):
    alert(event, 'ann@example.org', [beats[1]])
    event.plugins = plugins
    event.date_from = now() - timedelta(days=3)
    event.date_to = now() + timedelta(minutes=5)
    event.save()
    periodic_task.send(sender=None)
    assert ResaleAlert.objects.count() == 1
    event.date_to = now() - timedelta(minutes=5)
    event.save()
    periodic_task.send(sender=None)
    assert not ResaleAlert.objects.exists()


def alerts_left():
    periodic_task.send(sender=None)
    return ResaleAlert.objects.count()


@pytest.mark.django_db
def test_alerts_stay_until_the_resale_window_has_ended(event, beats):
    alert(event, 'ann@example.org', [beats[1]])
    event.date_from = now() - timedelta(days=3)
    event.date_to = now() - timedelta(days=2)
    event.save()
    event.settings.resale_ends = now() + timedelta(minutes=5)
    assert alerts_left() == 1
    event.settings.resale_ends = now() - timedelta(minutes=5)
    assert alerts_left() == 0


@pytest.mark.django_db
def test_alerts_stay_while_the_event_is_ahead_though_the_window_ended(event, beats):
    alert(event, 'ann@example.org', [beats[1]])
    event.settings.resale_ends = now() - timedelta(minutes=5)
    assert alerts_left() == 1


@pytest.mark.django_db
def test_a_series_keeps_its_alerts_while_a_date_is_left(event, beats):
    alert(event, 'ann@example.org', [beats[1]])
    event.has_subevents = True
    event.date_from = now() - timedelta(days=9)
    event.save()
    event.subevents.create(name='Past', date_from=now() - timedelta(days=9), active=True)
    last = event.subevents.create(name='Last', date_from=now() - timedelta(hours=1),
                                  date_to=now() + timedelta(hours=1), active=True)
    assert alerts_left() == 1
    last.date_to = now() - timedelta(minutes=5)
    last.save()
    assert alerts_left() == 0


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
    r = client.post(PAGE, {'started': stamp(), 'email': 'bot@example.org', 'items': [item.pk], 'website': 'x'}, REMOTE_ADDR=VISITOR)
    assert r.status_code == 302
    assert not ResaleAlert.objects.exists() and djmail.outbox == []
    calls = []

    def limited(key, *parameters, **kwargs):
        calls.append((key, parameters, kwargs))
        return True

    monkeypatch.setattr(views, 'rate_limit', limited)
    r = client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org', 'items': [item.pk]}, REMOTE_ADDR=VISITOR)
    assert r.status_code == 302
    assert not ResaleAlert.objects.exists() and djmail.outbox == []
    [(key, parameters, kwargs)] = calls
    assert (key, parameters) == ('resale_alert', (event.pk, VISITOR))
    assert (kwargs['max_num'], kwargs['expire_time']) == (5, 3600)


@pytest.mark.django_db
def test_no_alert_form_outside_the_window(client, event, beats, django_capture_on_commit_callbacks):
    ticket, item = beats
    a = alert(event, 'ann@example.org', [item])
    position = make_offer(event, ticket)
    offer(position)
    event.settings.resale_ends = now() - timedelta(hours=1)
    event.settings.resale_starts = now() - timedelta(days=2)
    r = client.get(PAGE)
    assert 'Resale is closed.' in r.content.decode()
    assert form_of(r) is None
    r = client.post(PAGE, {'started': stamp(), 'email': 'bob@example.org', 'items': [item.pk]}, REMOTE_ADDR=VISITOR)
    assert ResaleAlert.objects.filter(email='bob@example.org').count() == 0
    djmail.outbox = []
    notify_alerts.apply(args=(event.pk, item.pk, position.order_id, position.pk), throw=True)
    assert djmail.outbox == []
    assert ResaleAlert.objects.filter(pk=a.pk).exists()


@pytest.mark.django_db
def test_an_address_pretix_cannot_tell_is_not_limited(client, event, beats, monkeypatch):
    calls = []
    monkeypatch.setattr(views, 'rate_limit', lambda *a, **k: calls.append(a) or True)
    djmail.outbox = []
    monkeypatch.setattr(views, 'client_network', lambda request: None)
    client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org', 'items': [beats[1].pk]}, REMOTE_ADDR=VISITOR)
    # Only the limit on the emails to one address, which holds without the network.
    assert calls == [('resale_alert_mail', event.pk, 'ann@example.org')]
    assert djmail.outbox == []
    assert ResaleAlert.objects.count() == 1


@pytest.mark.django_db
def test_bad_email_error_renders_at_the_field(client, event, beats):
    r = client.post(PAGE, {'started': stamp(), 'email': 'nonsense', 'items': [beats[1].pk]}, REMOTE_ADDR=VISITOR)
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
    r = client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org'}, REMOTE_ADDR=VISITOR)
    fieldset = form_of(r).find('fieldset')
    assert 'Choose at least one ticket.' in fieldset.get_text()


@pytest.mark.django_db
def test_an_unlisted_product_has_its_own_error(client, event, beats):
    other = event.items.create(name='Other', default_price=Decimal('5.00'))
    r = client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org', 'items': [other.pk]}, REMOTE_ADDR=VISITOR)
    assert 'This ticket is no longer available.' in r.content.decode()
    assert 'Choose at least one ticket.' not in r.content.decode()
    assert not ResaleAlert.objects.exists()


@pytest.mark.django_db
def test_post_is_refused_while_every_product_has_a_free_place(client, event, beats):
    ticket, item = beats
    offer(make_offer(event, ticket))
    djmail.outbox = []
    r = client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org', 'items': [item.pk]}, REMOTE_ADDR=VISITOR)
    assert r.status_code == 302
    assert not ResaleAlert.objects.exists()
    assert djmail.outbox == []


# The alert pop-up (Task 11b).

EXPIRED = 'This page has expired. Please try again.'


def dialog_of(response):
    return soup(response).select_one('dialog#alert-dialog')


def done_of(response):
    dialog = dialog_of(response)
    return dialog.select_one('.sheet-done') if dialog is not None else None


def started_of(response):
    return form_of(response).select_one('input[name=started]')['value']


@pytest.mark.django_db
def test_alert_button_opens_the_dialog_and_works_without_scripts(client, event, beats):
    r = client.get(PAGE)
    button = soup(r).select_one('.list-head a.btn-chip')
    assert button['href'] == '?alert=1'
    assert button['data-dialog'] == 'alert-dialog'
    assert button.select_one('i.fa-solid.fa-bell[aria-hidden="true"]') is not None
    assert button.get_text(strip=True) == 'Create alert'
    dialog = dialog_of(r)
    assert 'sheet' in dialog['class'] and not dialog.has_attr('open')
    assert dialog.select_one('#alert-dialog-title').get_text(strip=True) == 'Create alert'
    assert dialog['aria-labelledby'] == 'alert-dialog-title'
    assert 'Choose which tickets you want an email about as soon as someone offers them.' in dialog.get_text()
    scripts = [s['src'] for s in soup(r).select('script[type=module][src]')]
    assert any('pretixpresale/shop/js/dialog.js' in s for s in scripts)
    assert any('pretixplugins/resale/alert.js' in s for s in scripts)
    # Without scripts the link reloads the page with the pop-up open, as a panel.
    dialog = dialog_of(client.get(PAGE + '?alert=1'))
    assert dialog.has_attr('open')
    assert dialog.select_one('form#resale-alert') is not None


@pytest.mark.django_db
def test_alert_param_while_everything_is_free_shows_no_dialog(client, event, beats):
    offer(make_offer(event, beats[0]))
    r = client.get(PAGE + '?alert=1')
    assert r.status_code == 200
    assert dialog_of(r) is None
    assert soup(r).select('[data-dialog="alert-dialog"]') == []


@pytest.mark.django_db
def test_a_product_off_sale_counts_as_unavailable(client, event, beats):
    ticket, item = beats
    offer(make_offer(event, ticket))
    item.available_until = now() - timedelta(minutes=1)
    item.save()
    r = client.get(PAGE)
    assert soup(r).select_one('[data-dialog="alert-dialog"]') is not None
    assert form_of(r).select_one('input[name=items]').has_attr('checked')
    client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org', 'items': [item.pk]}, REMOTE_ADDR=VISITOR)
    assert ResaleAlert.objects.filter(email='ann@example.org').exists()


@pytest.mark.django_db
def test_dialog_ticks_unavailable_and_counts_available(client, event, two):
    (t1, i1), (t2, i2) = two
    offer(make_offer(event, t2))
    tiles = {t.select_one('input')['value']: t for t in form_of(client.get(PAGE)).select('.pay-tiles label.pay-tile')}
    assert set(tiles) == {str(i1.pk), str(i2.pk)}
    out, free = tiles[str(i1.pk)], tiles[str(i2.pk)]
    assert out.select_one('input[type=checkbox][name=items]').has_attr('checked')
    assert out.select_one('.state') is None
    assert not free.select_one('input').has_attr('checked')
    assert free.select_one('.state').get_text(strip=True) == '1 for sale'
    assert out.select_one('.name').get_text(strip=True) == 'Beats (resale)'
    assert out.select_one('.tick') is not None


@pytest.mark.django_db
def test_dialog_is_open_without_scripts_on_errors_and_done(client, event, beats):
    r = client.post(PAGE, {'started': stamp(), 'email': 'nonsense', 'items': [beats[1].pk]}, REMOTE_ADDR=VISITOR)
    assert r.status_code == 200
    assert dialog_of(r).has_attr('open')
    r = client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org', 'items': [beats[1].pk]},
                    REMOTE_ADDR=VISITOR, follow=True)
    assert dialog_of(r).has_attr('open')
    assert done_of(r) is not None


def assert_no_nested_forms(doc):
    for form in doc.select('form'):
        assert form.find_parent('form') is None, form


@pytest.mark.django_db
def test_dialog_has_no_nested_form(client, event, beats):
    r = client.get(PAGE + '?alert=1')
    doc = soup(r)
    assert_no_nested_forms(doc)
    dialog = dialog_of(r)
    assert dialog.find_parent('form') is None
    close = dialog.select_one('.sheet-head button.sheet-close')
    assert close.find_parent('form')['method'] == 'dialog'
    assert close['aria-label'] == 'Close'
    assert close.find_parent('form', id='resale-alert') is None
    r = client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org', 'items': [beats[1].pk]},
                    REMOTE_ADDR=VISITOR, follow=True)
    assert_no_nested_forms(soup(r))
    button = done_of(r).select_one('button')
    assert button.get_text(strip=True) == 'Close'
    assert button.find_parent('form')['method'] == 'dialog'


@pytest.mark.django_db
def test_signed_up_page_shows_the_done_state_with_the_address(client, event, beats):
    r = client.post(PAGE, {'started': stamp(), 'email': 'Ann@Example.org', 'items': [beats[1].pk]},
                    REMOTE_ADDR=VISITOR)
    assert r.status_code == 302
    assert r['Location'] == PAGE
    assert 'ann' not in r['Location'].lower()
    r = client.get(r['Location'])
    done = done_of(r)
    assert done.select_one('h2').get_text(strip=True) == 'Alert created'
    assert done.select_one('b').get_text() == 'Ann@Example.org'
    text = done.get_text(' ', strip=True)
    assert ('We will email you at Ann@Example.org as soon as a ticket is offered. Everyone with an alert gets '
            'that email at the same time: whoever puts the ticket in their cart first and then checks out '
            'gets it.') in text
    assert 'You will also get a confirmation by email, at most once a day, with a link to stop the alert.' in text
    # The form is there, hidden: closing the done state shows it (alert.js),
    # so "Create alert" opens the form, not the done state again.
    dialog = dialog_of(r)
    assert dialog['aria-labelledby'] == 'alert-done-title'
    assert done.select_one('h2')['id'] == 'alert-done-title'
    assert form_of(r).find_parent(class_='sheet-form').has_attr('hidden')
    assert form_of(r).find_parent(class_='sheet-done') is None
    # Task 11's flash message is gone: nothing is said twice.
    assert 'We will email you when a ticket is offered for resale.' not in r.content.decode()


@pytest.mark.django_db
def test_done_state_shows_once(client, event, beats):
    client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org', 'items': [beats[1].pk]}, REMOTE_ADDR=VISITOR)
    assert done_of(client.get(PAGE)) is not None
    r = client.get(PAGE)
    assert done_of(r) is None
    assert not dialog_of(r).has_attr('open')
    assert form_of(r) is not None
    assert not form_of(r).find_parent(class_='sheet-form').has_attr('hidden')


@pytest.mark.django_db
def test_done_state_waits_while_resale_is_closed(client, event, beats):
    client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org', 'items': [beats[1].pk]}, REMOTE_ADDR=VISITOR)
    event.settings.resale_ends = now() - timedelta(hours=1)
    event.settings.resale_starts = now() - timedelta(days=2)
    r = client.get(PAGE)
    assert 'Resale is closed.' in r.content.decode()
    assert dialog_of(r) is None
    # Open again, the page shows the done state it could not show before.
    del event.settings.resale_ends
    del event.settings.resale_starts
    assert 'ann@example.org' in done_of(client.get(PAGE)).get_text()


@pytest.mark.django_db
def test_dialog_opened_by_the_server_is_a_panel(client, event, beats):
    assert 'is-panel' not in dialog_of(client.get(PAGE))['class']
    assert 'is-panel' in dialog_of(client.get(PAGE + '?alert=1'))['class']
    client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org', 'items': [beats[1].pk]}, REMOTE_ADDR=VISITOR)
    assert 'is-panel' in dialog_of(client.get(PAGE))['class']


def test_panel_and_title_styles_need_no_modal_support_and_no_core_utilities():
    from django.contrib.staticfiles import finders
    css = open(finders.find('pretixplugins/resale/resale.css')).read()
    assert 'dialog.sheet.is-panel[open]' in css
    assert ':modal' not in css
    # The title is not restyled: it stays left-aligned, as on the mock-ups.
    assert '.sheet-head h2' not in css
    # Utilities Tailwind compiles only for core templates are not used here.
    from django.template.loader import get_template
    page = open(get_template('pretixplugins/resale/page.html').origin.name).read()
    for cls in ('w-full', 'text-lg', 'font-semibold', 'text-center'):
        assert cls not in page
    js = open(finders.find('pretixplugins/resale/alert.js')).read()
    assert 'classList.remove("is-panel")' in js


@pytest.mark.django_db
def test_post_faster_than_three_seconds_stores_nothing(client, event, beats):
    started = started_of(client.get(PAGE))
    djmail.outbox = []
    r = client.post(PAGE, {'started': started, 'email': 'ann@example.org', 'items': [beats[1].pk]},
                    REMOTE_ADDR=VISITOR)
    assert r.status_code == 302
    assert not ResaleAlert.objects.exists() and djmail.outbox == []
    assert 'ann@example.org' in done_of(client.get(PAGE)).get_text()
    for age in (1, 2):
        client.post(PAGE, {'started': stamp(age=age), 'email': 'ann@example.org', 'items': [beats[1].pk]},
                    REMOTE_ADDR=VISITOR)
        assert not ResaleAlert.objects.exists()
    # Just under three seconds is still too soon.
    with mock.patch.object(resale_forms, '_now', return_value=time.time() + 2.9):
        client.post(PAGE, {'started': stamp(age=0), 'email': 'ann@example.org', 'items': [beats[1].pk]},
                    REMOTE_ADDR=VISITOR)
    assert not ResaleAlert.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize('started', [None, '', 'nonsense', 'alert:1abc:forged',
                                     TimestampSigner(salt='other').sign('alert')],
                         # Fixed names: the last stamp holds the time, and every test worker must collect the same.
                         ids=['missing', 'empty', 'nonsense', 'forged', 'other salt'])
def test_post_with_a_missing_or_bad_stamp_asks_to_try_again(client, event, beats, started):
    data = {'email': 'ann@example.org', 'items': [beats[1].pk]}
    if started is not None:
        data['started'] = started
    djmail.outbox = []
    r = client.post(PAGE, data, REMOTE_ADDR=VISITOR)
    assert r.status_code == 200
    assert EXPIRED in form_of(r).get_text()
    assert dialog_of(r).has_attr('open')
    assert not ResaleAlert.objects.exists() and djmail.outbox == []
    # The new stamp is dated ten seconds back.
    age = resale_forms.stamp_age(started_of(r))
    assert 9 <= age <= 12
    # What was posted stays filled in.
    assert form_of(r).select_one('input[name=email]')['value'] == 'ann@example.org'


@pytest.mark.django_db
def test_post_after_three_seconds_is_stored(client, event, beats):
    r = client.post(PAGE, {'started': stamp(age=3), 'email': 'ann@example.org', 'items': [beats[1].pk]},
                    REMOTE_ADDR=VISITOR)
    assert r.status_code == 302
    assert ResaleAlert.objects.filter(email='ann@example.org').exists()


@pytest.mark.django_db
def test_corrected_form_keeps_its_first_stamp(client, event, beats):
    first = stamp(age=5)
    r = client.post(PAGE, {'started': first, 'email': 'nonsense', 'items': [beats[1].pk]}, REMOTE_ADDR=VISITOR)
    assert r.status_code == 200
    assert started_of(r) == first
    assert EXPIRED not in r.content.decode()


@pytest.mark.django_db
def test_expired_stamp_asks_to_try_again(client, event, beats):
    started = started_of(client.get(PAGE))
    later = time.time() + 86400 + 60
    with mock.patch.object(resale_forms, '_now', return_value=later):
        r = client.post(PAGE, {'started': started, 'email': 'ann@example.org', 'items': [beats[1].pk]},
                        REMOTE_ADDR=VISITOR)
    assert r.status_code == 200
    assert EXPIRED in form_of(r).get_text()
    assert not ResaleAlert.objects.exists()
    # Just under a day is still good.
    with mock.patch.object(resale_forms, '_now', return_value=time.time() + 86400 - 60):
        r = client.post(PAGE, {'started': started, 'email': 'ann@example.org', 'items': [beats[1].pk]},
                        REMOTE_ADDR=VISITOR)
    assert r.status_code == 302
    assert ResaleAlert.objects.exists()


@pytest.mark.django_db
def test_corrected_form_after_expiry_is_stored_at_once(client, event, beats):
    r = client.post(PAGE, {'email': 'ann@example.org', 'items': [beats[1].pk]}, REMOTE_ADDR=VISITOR)
    assert EXPIRED in r.content.decode()
    r = client.post(PAGE, {'started': started_of(r), 'email': 'ann@example.org', 'items': [beats[1].pk]},
                    REMOTE_ADDR=VISITOR)
    assert r.status_code == 302
    assert ResaleAlert.objects.filter(email='ann@example.org').exists()


@pytest.mark.django_db
@pytest.mark.parametrize('refusal', ['honeypot', 'young', 'rate_limit'])
def test_refused_posts_show_the_same_done_state(client, event, beats, monkeypatch, refusal):
    data = {'started': stamp(), 'items': [beats[1].pk], 'email': '  ann@example.org  '}
    if refusal == 'honeypot':
        data['website'] = 'x'
    elif refusal == 'young':
        data['started'] = stamp(age=0)
    else:
        monkeypatch.setattr(views, 'rate_limit', lambda *a, **k: True)
    djmail.outbox = []
    r = client.post(PAGE, data, REMOTE_ADDR=VISITOR)
    assert r.status_code == 302 and r['Location'] == PAGE
    assert not ResaleAlert.objects.exists() and djmail.outbox == []
    refused = done_of(client.get(PAGE))
    # A sign-up that is stored answers the same.
    monkeypatch.undo()
    client.post(PAGE, {**data, 'website': '', 'started': stamp()}, REMOTE_ADDR=VISITOR)
    assert ResaleAlert.objects.exists()
    stored = done_of(client.get(PAGE))
    assert str(refused) == str(stored)
    assert refused.select_one('b').get_text() == 'ann@example.org'


@pytest.mark.django_db
def test_refused_posts_show_the_address_escaped_and_cut(client, event, beats):
    data = {'started': stamp(), 'items': [beats[1].pk], 'website': 'x'}
    client.post(PAGE, {**data, 'email': '<script>alert(1)</script>'}, REMOTE_ADDR=VISITOR)
    html = client.get(PAGE).content.decode()
    assert '<script>alert(1)</script>' not in html
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in html
    client.post(PAGE, {**data, 'email': 'a' * 300}, REMOTE_ADDR=VISITOR)
    shown = done_of(client.get(PAGE)).select_one('b').get_text()
    assert shown == 'a' * 254


# The plugin's signals.

@pytest.fixture
def receiver_of():
    """Connects a receiver to one of the plugin's signals for the test, as
    pretix's own, so it is sent for any event."""
    connected = []

    def connect(signal, receiver):
        setattr(receiver, '__mocked_app', 'CORE')
        signal.connect(receiver, weak=False, dispatch_uid='test-%d' % id(receiver))
        connected.append((signal, receiver))
        return receiver

    yield connect
    for signal, receiver in connected:
        signal.disconnect(dispatch_uid='test-%d' % id(receiver))


@pytest.mark.django_db
def test_alert_form_fields_receiver_adds_a_field(client, event, beats, receiver_of,
                                                 django_capture_on_commit_callbacks):
    from django import forms
    received = []

    def fields(sender, **kwargs):
        return {'news': forms.BooleanField(label='Keep me posted', required=False)}

    receiver_of(resale_signals.alert_form_fields, fields)
    receiver_of(resale_signals.alert_stored, lambda sender, **kwargs: received.append(kwargs))
    form = form_of(client.get(PAGE))
    names = [i['name'] for i in form.select('input[name]') if i['name'] != 'csrfmiddlewaretoken']
    assert names.index('email') < names.index('news')
    assert 'Keep me posted' in form.get_text()
    with django_capture_on_commit_callbacks(execute=True):
        client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org', 'items': [beats[1].pk], 'news': 'on'},
                    REMOTE_ADDR=VISITOR)
    [kwargs] = received
    assert kwargs['data'] == {'news': True}


@pytest.mark.django_db
def test_alert_form_fields_are_copied_per_form(event, receiver_of):
    from django import forms
    shared = forms.CharField(required=False)
    receiver_of(resale_signals.alert_form_fields, lambda sender, **kwargs: {'code': shared})
    one = resale_forms.AlertForm(event=event)
    two = resale_forms.AlertForm(event=event)
    assert one.fields['code'] is not shared and one.fields['code'] is not two.fields['code']
    assert one.fields['code'].widget is not shared.widget


@pytest.mark.django_db
def test_failing_alert_form_fields_receiver_is_logged_and_skipped(client, event, beats, receiver_of, caplog):
    from django import forms

    def broken(sender, **kwargs):
        raise RuntimeError('broken plugin')

    receiver_of(resale_signals.alert_form_fields, broken)
    receiver_of(resale_signals.alert_form_fields,
                lambda sender, **kwargs: {'news': forms.BooleanField(label='Keep me posted', required=False)})
    with caplog.at_level('ERROR', logger='pretix.plugins.resale.forms'):
        r = client.get(PAGE + '?alert=1')
    assert r.status_code == 200
    assert 'Keep me posted' in form_of(r).get_text()
    [record] = [rec for rec in caplog.records if rec.name == 'pretix.plugins.resale.forms']
    assert 'alert_form_fields' in record.getMessage()
    assert isinstance(record.exc_info[1], RuntimeError)
    r = client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org', 'items': [beats[1].pk]},
                    REMOTE_ADDR=VISITOR)
    assert r.status_code == 302
    assert ResaleAlert.objects.filter(email='ann@example.org').exists()


@pytest.mark.django_db
def test_alert_form_fields_cannot_replace_the_forms_own(client, event, beats, receiver_of):
    from django import forms

    def fields(sender, **kwargs):
        return {name: forms.CharField(label='Replaced %s' % name, required=False)
                for name in ('email', 'items', 'website', 'started')}

    receiver_of(resale_signals.alert_form_fields, fields)
    r = client.get(PAGE)
    assert 'Replaced' not in r.content.decode()
    client.post(PAGE, {'started': stamp(), 'email': 'nonsense', 'items': [beats[1].pk]}, REMOTE_ADDR=VISITOR)
    assert not ResaleAlert.objects.exists()


@pytest.mark.django_db
def test_alert_stored_is_sent_after_commit_with_the_cleaned_data(
        client, event, beats, receiver_of, django_capture_on_commit_callbacks):
    from django import forms
    received = []

    def stored(sender, email, locale, data, **kwargs):
        # The alert is in the database when the receiver hears of it.
        received.append((sender, email, locale, data, ResaleAlert.objects.filter(email=email).exists()))

    receiver_of(resale_signals.alert_form_fields,
                lambda sender, **kwargs: {'age': forms.IntegerField(required=False)})
    receiver_of(resale_signals.alert_stored, stored)
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        client.post(PAGE, {'started': stamp(), 'email': 'Ann@Example.org', 'items': [beats[1].pk], 'age': '42'},
                    REMOTE_ADDR=VISITOR)
    assert received == []
    for callback in callbacks:
        callback()
    [(sender, email, locale, data, exists)] = received
    assert sender == event
    assert email == 'ann@example.org'
    assert locale == 'en'
    assert data == {'age': 42}
    assert exists


@pytest.mark.django_db
@pytest.mark.parametrize('refusal', ['honeypot', 'young', 'expired', 'rate_limit'])
def test_alert_stored_is_not_sent_for_the_honeypot_the_stamp_or_the_rate_limit(
        client, event, beats, receiver_of, monkeypatch, django_capture_on_commit_callbacks, refusal):
    received = []
    receiver_of(resale_signals.alert_stored, lambda sender, **kwargs: received.append(kwargs))
    data = {'started': stamp(), 'items': [beats[1].pk], 'email': 'ann@example.org'}
    if refusal == 'honeypot':
        data['website'] = 'x'
    elif refusal == 'young':
        data['started'] = stamp(age=0)
    elif refusal == 'expired':
        data['started'] = stamp(age=2 * 86400)
    else:
        monkeypatch.setattr(views, 'rate_limit', lambda *a, **k: True)
    with django_capture_on_commit_callbacks(execute=True):
        client.post(PAGE, data, REMOTE_ADDR=VISITOR)
    assert received == []
    assert not ResaleAlert.objects.exists()


@pytest.mark.django_db
def test_a_failing_alert_stored_receiver_does_not_fail_the_sign_up(client, event, beats, receiver_of,
                                                                   django_capture_on_commit_callbacks, caplog):
    received = []

    def broken(sender, **kwargs):
        raise RuntimeError('newsletter down')

    receiver_of(resale_signals.alert_stored, broken)
    receiver_of(resale_signals.alert_stored, lambda sender, **kwargs: received.append(kwargs))
    djmail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(PAGE, {'started': stamp(), 'email': 'ann@example.org', 'items': [beats[1].pk]},
                        REMOTE_ADDR=VISITOR)
    assert r.status_code == 302
    assert ResaleAlert.objects.filter(email='ann@example.org').exists()
    assert len(mails_to('ann@example.org')) == 1
    assert len(received) == 1
    assert 'newsletter down' in caplog.text


@pytest.mark.django_db
def test_one_address_gets_one_confirmation_a_day(client, event, two, monkeypatch):
    """Anyone can post anyone's address; the page answers the same each time."""
    (t1, i1), (t2, i2) = two
    counts = {}

    def limiter(key, *parameters, max_num, expire_time):
        if key != 'resale_alert_mail':
            return False
        assert (max_num, expire_time) == (1, 86400)
        counts[parameters] = counts.get(parameters, 0) + 1
        return counts[parameters] > max_num

    monkeypatch.setattr(views, 'rate_limit', limiter)
    djmail.outbox = []
    for email, item in (('Ann@example.org', i1), ('ann@example.org', i1), ('ann@example.org', i2)):
        r = client.post(PAGE, {'started': stamp(), 'email': email, 'items': [item.pk]}, REMOTE_ADDR=VISITOR)
        assert r.status_code == 302
        # Stopped, and posted again by someone else: still no second email.
        if item == i1:
            ResaleAlert.objects.all().delete()
    assert len(mails_to('ann@example.org')) == 1
    assert list(ResaleAlert.objects.get().items.all()) == [i2]
    client.post(PAGE, {'started': stamp(), 'email': 'bob@example.org', 'items': [i1.pk]}, REMOTE_ADDR=VISITOR)
    assert len(mails_to('bob@example.org')) == 1


def failing_for(monkeypatch, address, times):
    """Makes the alert email to the address fail the first `times` times."""
    real, left = offers.send_alert_mail, [times]

    def send(alert, mail_texts, items):
        if alert.email == address and left[0]:
            left[0] -= 1
            # After the notice was stored: it has to go with the email.
            raise DatabaseError('no connection')
        return real(alert, mail_texts, items)

    monkeypatch.setattr(offers, 'send_alert_mail', send)


@pytest.mark.django_db
@pytest.mark.parametrize('times', [1, 3])
def test_a_failed_alert_email_is_tried_again_and_holds_up_no_other(event, beats, monkeypatch, times,
                                                                   django_capture_on_commit_callbacks):
    ticket, item = beats
    for name in ('ann', 'bob', 'cas'):
        alert(event, name + '@example.org', [item])
    failing_for(monkeypatch, 'bob@example.org', times)
    run_offer(event, ticket, django_capture_on_commit_callbacks)
    for name in ('ann', 'bob', 'cas'):
        assert len(mails_to(name + '@example.org')) == 1, name
    order = Order.objects.get(code='SELL1')
    assert not order.all_logentries().filter(action_type=offers.FAILED).exists()


@pytest.mark.django_db
def test_an_alert_email_that_keeps_failing_is_reported_and_starts_no_pause(event, beats, monkeypatch,
                                                                           django_capture_on_commit_callbacks):
    ticket, item = beats
    for name in ('ann', 'bob', 'cas'):
        alert(event, name + '@example.org', [item])
    failing_for(monkeypatch, 'bob@example.org', 6)
    run_offer(event, ticket, django_capture_on_commit_callbacks)
    assert [len(mails_to(n + '@example.org')) for n in ('ann', 'bob', 'cas')] == [1, 0, 1]
    order = Order.objects.get(code='SELL1')
    entry = order.all_logentries().get(action_type=offers.FAILED)
    assert (entry.parsed_data['step'], entry.parsed_data['failed']) == ('alerts', 1)
    assert entry.notification_type is not None
    assert 'example.org' not in entry.data
    # The ticket offered again reaches only the one who has not heard.
    position = order.positions.get()
    withdraw(position.resale_offers.get())
    with django_capture_on_commit_callbacks(execute=True):
        offer(position)
    assert [len(mails_to(n + '@example.org')) for n in ('ann', 'bob', 'cas')] == [1, 1, 1]


@pytest.mark.django_db
def test_an_alert_stopped_meanwhile_is_not_mailed(event, beats, monkeypatch, django_capture_on_commit_callbacks):
    ticket, item = beats
    alert(event, 'ann@example.org', [item])
    alert(event, 'bob@example.org', [item])
    real = offers.send_alert_mail

    def stop_the_other(a, mail_texts, items):
        ResaleAlert.objects.exclude(pk=a.pk).delete()
        return real(a, mail_texts, items)

    monkeypatch.setattr(offers, 'send_alert_mail', stop_the_other)
    run_offer(event, ticket, django_capture_on_commit_callbacks)
    assert len(mails_to('ann@example.org')) + len(mails_to('bob@example.org')) == 1
