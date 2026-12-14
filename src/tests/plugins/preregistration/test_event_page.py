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
from pretix.base.views.redirect import safelink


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
    assert email['autocomplete'] == 'email'
    label = form.select_one('label[for="{}"]'.format(email['id']))
    assert label.find(string=True).strip() == 'Email'  # the shop's renderer adds a "required" marker after it
    honeypot = form.select_one('input[name="website"]')
    # The attribute hides it whatever the stylesheet holds.
    assert honeypot.has_attr('hidden') and 'hidden' in honeypot['class']
    assert honeypot['tabindex'] == '-1' and honeypot['autocomplete'] == 'off'
    assert honeypot['aria-hidden'] == 'true'
    assert form.select_one('button[type="submit"]') is not None
    assert doc.select_one('#preregistration-notice') is None


@pytest.mark.django_db
def test_notice_during_head_start(client, event, ticket):
    set_phase(event, 'headstart')
    doc = shop_page(client, event)
    notice = doc.select_one('#preregistration-notice')
    assert notice is not None
    assert notice.select_one('h2').get_text(strip=True) == 'The presale for those who signed up is running'
    text = notice.get_text(' ', strip=True)
    assert 'Signing up has closed.' in text
    assert 'If you signed up, your personal link is in your email.' in text
    assert doc.select_one('#preregistration-signup') is None


@pytest.mark.django_db
def test_notice_takes_the_code_from_the_email(client, event, ticket):
    # The email says the code can be typed into the shop; during the head start
    # the shop has no other place for it.
    set_phase(event, 'headstart')
    form = shop_page(client, event).select_one('#preregistration-notice form')
    assert form['method'] == 'get'
    assert form['action'] == '/{}/{}/redeem'.format(event.organizer.slug, event.slug)
    code = form.select_one('input[name="voucher"]')
    assert code.has_attr('required')
    assert form.select_one('label[for="{}"]'.format(code['id'])).get_text(strip=True) == 'Voucher code'
    assert form.select_one('button[type="submit"]').get_text(strip=True) == 'Redeem voucher'


@pytest.mark.django_db
def test_notice_code_opens_the_link_page(client, event, ticket):
    set_phase(event, 'headstart')
    with scopes_disabled():
        voucher = Voucher.objects.create(event=event, item=ticket, max_usages=4, allow_before_presale_start=True)
    doc = shop_page(client, event, 'redeem?voucher={}'.format(voucher.code.lower()))
    assert doc.select_one('input[name="item_{}"][type="number"]'.format(ticket.pk)) is not None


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
def test_cards_show_prices_and_wait_for_the_sale_start(client, event, ticket, name):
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
    ('nl-informal', 'Schrijf je in voor de voorverkoop', 'De inschrijving is gesloten.'),
    ('nl', 'Schrijf u in voor de voorverkoop', 'De inschrijving is gesloten.'),
])
def test_blocks_in_dutch(client, event, ticket, locale, signup, notice):
    event.settings.locales = ['en', locale]
    client.cookies['pretix_language'] = locale
    set_phase(event, 'signup')
    assert shop_page(client, event).select_one('#preregistration-signup h2').get_text(strip=True) == signup
    set_phase(event, 'headstart')
    assert notice in shop_page(client, event).select_one('#preregistration-notice').get_text(' ', strip=True)


@pytest.mark.django_db
def test_notice_leaves_the_sale_start_to_pretixs_alert(client, event, ticket):
    # pretix's alert above gives the date and time; the notice does not repeat them.
    set_phase(event, 'headstart')
    doc = shop_page(client, event)
    notice = doc.select_one('#preregistration-notice')
    assert notice.select_one('time') is None
    assert 'The public sale starts' not in notice.get_text(' ', strip=True)
    assert 'The booking period for this event will start on' in doc.select_one('.alert-info').get_text(' ', strip=True)


@pytest.mark.django_db
def test_wrong_address_comes_back_with_the_error_on_the_page(client, event, ticket):
    set_phase(event, 'signup')
    r = client.post('/{}/{}/preregistration/'.format(event.organizer.slug, event.slug),
                    {'email': 'not-an-address'}, follow=True)
    assert r.status_code == 200
    doc = BeautifulSoup(r.content.decode(), 'lxml')
    block = doc.select_one('#preregistration-signup')
    # What was typed stays, and the error is at the field, named by it.
    email = block.select_one('input[name="email"]')
    assert email['value'] == 'not-an-address'
    error = block.select_one('.field-error')
    assert 'Enter a valid email address.' in error.get_text(' ', strip=True)
    assert error['id'] in email['aria-describedby'].split()
    assert not [a for a in doc.select('.alert-danger') if 'Enter a valid' in a.get_text()]
    # Once: the next visit has an empty form.
    again = shop_page(client, event).select_one('#preregistration-signup')
    assert not again.select_one('input[name="email"]').get('value') and again.select_one('.field-error') is None


@pytest.mark.django_db
def test_signup_block_says_what_the_address_is_for(client, event, ticket):
    set_phase(event, 'signup')
    block = shop_page(client, event).select_one('#preregistration-signup')
    assert 'We use your email address only to send you the link.' in block.get_text(' ', strip=True)
    assert block.select_one('a') is None
    event.settings.privacy_url = 'https://example.org/privacy'
    link = shop_page(client, event).select_one('#preregistration-signup a')
    assert link.get_text(strip=True) == 'Privacy policy'
    assert link['href'] == safelink('https://example.org/privacy')


@pytest.mark.django_db
@pytest.mark.parametrize('locale,button,privacy', [
    ('nl', 'Inschrijven', 'We gebruiken uw e-mailadres alleen om u de link te sturen.'),
    ('nl-informal', 'Inschrijven', 'We gebruiken je e-mailadres alleen om je de link te sturen.'),
    ('de', 'Anmelden', 'Wir verwenden Ihre E-Mail-Adresse nur, um Ihnen den Link zu senden.'),
    ('de-informal', 'Anmelden', 'Wir verwenden deine E-Mail-Adresse nur, um dir den Link zu senden.'),
])
def test_signup_button_has_its_own_translation(client, event, ticket, locale, button, privacy):
    # In context: German "Anmelden" also means "log in".
    event.settings.locales = ['en', locale]
    client.cookies['pretix_language'] = locale
    set_phase(event, 'signup')
    block = shop_page(client, event).select_one('#preregistration-signup')
    assert block.select_one('button[type="submit"]').get_text(strip=True) == button
    assert privacy in block.get_text(' ', strip=True)


@pytest.mark.django_db
def test_no_block_for_an_event_series(client, event, ticket):
    set_phase(event, 'signup')
    event.has_subevents = True
    event.save()
    with scopes_disabled():
        event.subevents.create(name='One date', date_from=now() + timedelta(days=30), active=True)
    doc = shop_page(client, event)
    assert doc.select_one('#preregistration-signup') is None


@pytest.mark.django_db
def test_a_refused_address_does_not_outlive_the_signup(client, event, ticket):
    set_phase(event, 'signup')
    client.post('/{}/{}/preregistration/'.format(event.organizer.slug, event.slug), {'email': 'not-an-address'})
    assert 'preregistration_form' in client.session
    set_phase(event, 'headstart')
    shop_page(client, event)
    assert 'preregistration_form' not in client.session


@pytest.mark.django_db
def test_a_mistyped_code_in_the_notice_says_the_code_is_unknown(client, event, ticket):
    set_phase(event, 'headstart')
    r = client.get('/{}/{}/redeem?voucher=NOPE'.format(event.organizer.slug, event.slug), follow=True)
    doc = BeautifulSoup(r.content.decode(), 'lxml')
    alerts = ' '.join(a.get_text(' ', strip=True) for a in doc.select('.alert-danger'))
    assert 'This voucher code is not known in our database.' in alerts
    assert 'has not yet started' not in alerts
    field = doc.select_one('#preregistration-code')
    assert field['aria-invalid'] == 'true'
    assert field['aria-describedby'] == 'error-message' and doc.select_one('#error-message')


@pytest.mark.django_db
def test_the_notice_field_is_marked_only_with_a_message_to_point_at(client, event, ticket):
    # A reload keeps ?voucher_invalid, but the message has been shown.
    set_phase(event, 'headstart')
    path = '/{}/{}/?voucher_invalid'.format(event.organizer.slug, event.slug)
    doc = BeautifulSoup(client.get(path).content.decode(), 'lxml')
    field = doc.select_one('#preregistration-code')
    assert not field.has_attr('aria-invalid') and not field.has_attr('aria-describedby')
