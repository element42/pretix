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
The order pages in the shop's look. The order page opens with the order's
state: a mark, a heading, the code and the status. A paid order lists its
tickets, a row each with its download buttons, and the event's date and
venue with a link to the calendar file; a pending one offers payment; an
expired or canceled one says so in one line. Plugins' order_info texts stand
in panels. Paying again, cancelling and changing details use the new frame;
changing products and gift cards keep pretix's frame, linked from the page.
"""
from decimal import Decimal

from bs4 import BeautifulSoup
from django_scopes import scopes_disabled
from i18nfield.strings import LazyI18nString

from pretix.base.models import Order, OrderPayment, OrderPosition

from .test_orders import BaseOrdersTest


class OrderPagesTest(BaseOrdersTest):
    def setUp(self):
        super().setUp()
        self.event.settings.set('ticket_download', True)
        del self.event.settings['ticket_download_date']

    def base(self):
        return '/%s/%s/' % (self.orga.slug, self.event.slug)

    def order_url(self, suffix=''):
        return '%sorder/%s/%s/%s' % (self.base(), self.order.code, self.order.secret, suffix)

    def page(self, url):
        response = self.client.get(url)
        assert response.status_code == 200, url
        return BeautifulSoup(response.content.decode(), 'lxml')

    def set_status(self, status):
        self.order.status = status
        self.order.save()

    def hero(self, doc):
        hero = doc.select_one('main .order-hero')
        assert hero is not None
        return hero

    def test_paid_order_page_heading_code_tickets_and_calendar(self):
        self.set_status(Order.STATUS_PAID)
        doc = self.page(self.order_url())
        assert doc.select_one('html')['data-frame'] == 'shop'
        hero = self.hero(doc)
        assert hero.select_one('.mark-paid')
        assert hero.h1.get_text(strip=True) == "You're in!"
        assert self.order.code in hero.get_text()
        assert hero.select_one('.status-paid').get_text(strip=True) == 'Paid'

        rows = doc.select('main section.rows .row')
        assert len(rows) == 1  # the canceled position is not a ticket
        assert 'Early-bird ticket' in rows[0].get_text()
        assert 'Peter' in rows[0].select_one('.sub').get_text()
        form = rows[0].select_one('form.download-btn-form')
        assert form['method'] == 'post'
        assert form['action'] == self.order_url('download/%d/testdummy' % self.ticket_pos.pk)
        assert form.has_attr('data-asynctask')
        assert form.select_one('button.btn-chip')

        when = doc.select_one('main .event-info')
        assert '2013' in when.get_text()
        assert when.select_one('a.small-link')['href'] == self.base() + 'ical'

    def test_pending_order_page_offers_payment(self):
        doc = self.page(self.order_url())
        hero = self.hero(doc)
        assert hero.select_one('.mark-pending')
        assert hero.h1.get_text(strip=True) == 'Almost done'
        assert hero.select_one('.status-pending').get_text(strip=True) == 'Payment pending'
        pay = doc.select_one('main a.btn-main')
        assert pay['href'] == self.order_url('pay/change')
        assert '23.00' in doc.select_one('main .order-state').get_text()
        assert not doc.select('main form.download-btn-form')

    def test_pending_order_page_lists_tickets_with_their_answers(self):
        with scopes_disabled():
            q = self.event.questions.create(question="Dietary needs", type="T")
            q.items.add(self.ticket)
            self.ticket_pos.answers.create(question=q, answer="Vegan")
        doc = self.page(self.order_url())
        rows = doc.select('main section.rows .row.cart-row')
        assert len(rows) == 1
        assert 'Peter' in rows[0].select_one('.sub').get_text()
        answers = rows[0].select_one('details.line-answers')
        terms = [dt.get_text(strip=True) for dt in answers.select('dl dt')]
        given = [dd.get_text(strip=True) for dd in answers.select('dl dd')]
        assert given[terms.index('Dietary needs')] == 'Vegan'
        assert not answers.has_attr('open')

    def test_order_page_keeps_the_legacy_hooks(self):
        doc = self.page(self.order_url('?thanks=yes'))
        assert 'pending' in doc.select_one('main .order-details').get_text().lower()
        assert len(doc.select('main .thank-you')) == 1
        assert not self.page(self.order_url()).select('main .thank-you')

    def test_ticket_rows_flag_a_blocked_ticket_and_the_voucher(self):
        self.set_status(Order.STATUS_PAID)
        with scopes_disabled():
            v = self.event.vouchers.create(code='SPRING')
            self.ticket_pos.voucher = v
            self.ticket_pos.blocked = ['unexplained']
            self.ticket_pos.save()
        row = self.page(self.order_url()).select_one('main section.rows .row')
        assert 'SPRING' in row.get_text()
        assert 'This ticket is blocked.' in row.get_text()

    def test_identical_tickets_without_downloads_have_a_row_each(self):
        # The order page lists each ticket, as pretix does once downloads
        # open, so a plugin's action (order_position_actions) can stand by it.
        with scopes_disabled():
            self.event.settings.set('attendee_names_asked', False)
            self.ticket.questions.clear()
            OrderPosition.objects.create(order=self.order, item=self.ticket, variation=None, price=Decimal("23"))
        doc = self.page(self.order_url())
        rows = doc.select('main section.rows .row')
        assert len(rows) == 2
        assert all('2 ×' not in r.select_one('.what').get_text() for r in rows)
        assert not rows[0].select('details.line-answers')
        # The order summary still counts them on one line.
        lines = doc.select('main details.basket-fold .basket-line')
        assert len(lines) == 1
        assert '2 × Early-bird ticket' in ' '.join(lines[0].get_text().split())

    def test_paid_order_page_folds_its_lines_and_total(self):
        self.set_status(Order.STATUS_PAID)
        doc = self.page(self.order_url())
        fold = doc.select_one('main details.basket-fold')
        assert 'Order summary' in fold.summary.get_text()
        assert 'Early-bird ticket' in fold.select_one('.basket-line').get_text()
        assert '23.00' in fold.summary.get_text()
        assert not fold.select('form')

    def test_your_information_stands_open(self):
        self.set_status(Order.STATUS_PAID)
        doc = self.page(self.order_url())
        panel = [d for d in doc.select('main details.form-panel')
                 if d.summary.get_text(strip=True) == 'Your information']
        assert len(panel) == 1
        # Open from the start, folding like the panels beside it.
        assert panel[0].has_attr('open')
        assert self.order.email in panel[0].get_text()

    def test_expired_and_cancelled_order_pages_are_short(self):
        for status, heading in ((Order.STATUS_EXPIRED, 'Order expired'), (Order.STATUS_CANCELED, 'Order canceled')):
            self.set_status(status)
            doc = self.page(self.order_url())
            hero = self.hero(doc)
            assert hero.select_one('.mark-closed')
            assert hero.h1.get_text(strip=True) == heading
            assert hero.select_one('.status-closed')
            state = doc.select_one('main .order-state')
            assert len(state.find_all('p')) == 1
            assert not doc.select('main section.rows')
            assert doc.select_one('main a.btn-main')['href'] == self.base()

    def test_order_info_signal_renders_on_order_page(self):
        self.event.settings.set('testdummy_order_info', True)
        self.set_status(Order.STATUS_PAID)
        doc = self.page(self.order_url())
        assert doc.select_one('main .panel > .testdummy-order-info-top')
        assert doc.select_one('main .panel > .testdummy-order-info')
        doc = self.page('%sticket/%s/%d/%s/' % (self.base(), self.order.code, self.ticket_pos.positionid,
                                                self.ticket_pos.web_secret))
        assert doc.select_one('html')['data-frame'] == 'shop'
        assert doc.select_one('main .panel > .testdummy-position-info-top')
        assert doc.select_one('main .panel > .testdummy-position-info')

    def test_order_info_signal_without_receivers_leaves_no_empty_panel(self):
        self.set_status(Order.STATUS_PAID)
        doc = self.page(self.order_url())
        assert not [p for p in doc.select('main .panel') if not p.get_text(strip=True)]

    def test_cancel_pay_again_and_modify_pages_use_new_frame(self):
        self.event.settings.set('cancel_allow_user', True)
        self.event.settings.set('allow_modifications', 'attendee')
        position = '%sticket/%s/%d/%s/' % (self.base(), self.order.code, self.ticket_pos.positionid,
                                           self.ticket_pos.web_secret)
        for url in (self.order_url('cancel'), self.order_url('pay/change'), self.order_url('modify'),
                    position + 'modify'):
            doc = self.page(url)
            assert doc.select_one('html')['data-frame'] == 'shop', url
            assert doc.select_one('main form .btn-main, main form button.btn-danger, main form button[type=submit]'), url

        with scopes_disabled():
            payment = self.order.payments.create(provider='banktransfer', amount=Decimal('23.00'),
                                                 state=OrderPayment.PAYMENT_STATE_CREATED)
        for url in (self.order_url('pay/%d/' % payment.pk), self.order_url('pay/%d/confirm' % payment.pk)):
            doc = self.page(url)
            assert doc.select_one('html')['data-frame'] == 'shop', url
            assert doc.select_one('main form .btn-main'), url

    def test_choosing_another_payment_method_goes_on_to_pay(self):
        # A method that needs nothing more goes on to its payment, not to a
        # page that names the method again and asks to pay.
        self.event.settings.set('payment_testdummy__enabled', True)
        response = self.client.post(self.order_url('pay/change'), {'payment': 'testdummy'})
        with scopes_disabled():
            payment = self.order.payments.last()
        assert payment.provider == 'testdummy'
        assert response.status_code == 302
        assert response['Location'] == self.order_url('pay/%d/complete' % payment.pk)
        response = self.client.get(response['Location'])
        assert response['Location'] == self.order_url() + '?thanks=yes'

    def test_paying_a_started_payment_again_goes_on_to_pay(self):
        self.event.settings.set('payment_testdummy__enabled', True)
        with scopes_disabled():
            payment = self.order.payments.create(provider='testdummy', amount=self.order.total,
                                                 state=OrderPayment.PAYMENT_STATE_CREATED)
        response = self.client.post(self.order_url('pay/%d/' % payment.pk), {'payment': 'testdummy'})
        assert response.status_code == 302
        assert response['Location'] == self.order_url('pay/%d/complete' % payment.pk)

    def test_change_products_page_stays_legacy_and_is_linked(self):
        self.event.settings.change_allow_user_variation = True
        self.event.settings.change_allow_user_price = 'any'
        with scopes_disabled():
            OrderPosition.objects.create(order=self.order, item=self.shirt, variation=self.shirt_red,
                                         price=Decimal('14'))
        doc = self.page(self.order_url())
        assert doc.select_one('main a[href="%s"]' % self.order_url('change'))
        doc = self.page(self.order_url('change'))
        assert doc.select_one('html')['data-frame'] == 'legacy'

    def bank_account(self):
        self.event.settings.set('payment_banktransfer_bank_details_type', 'sepa')
        self.event.settings.set('payment_banktransfer_bank_details_sepa_name', 'Example Foundation')
        self.event.settings.set('payment_banktransfer_bank_details_sepa_iban', 'NL91ABNA0417164300')
        self.event.settings.set('payment_banktransfer_bank_details_sepa_bic', 'ABNANL2A')
        self.event.settings.set('payment_banktransfer_bank_details_sepa_bank', 'Example Bank')

    def pending_bank_transfer(self):
        self.bank_account()
        with scopes_disabled():
            self.order.payments.create(provider='banktransfer', amount=Decimal('23.00'), process_initiated=True,
                                       state=OrderPayment.PAYMENT_STATE_CREATED)
        return self.page(self.order_url())

    def test_bank_transfer_details_stand_in_a_table_with_copy_buttons(self):
        doc = self.pending_bank_transfer()
        rows = doc.select('main .order-state dl.bank-details > div')
        pairs = [(r.dt.get_text(strip=True), r.dd.select_one('.value').get_text(strip=True)) for r in rows]
        labels = [label for label, _ in pairs]
        assert labels == ['Reference code', 'Amount', 'Account holder', 'IBAN', 'BIC', 'Bank']
        code = pairs[0][1]
        assert code.endswith(self.order.code)
        assert 'bank-row-key' in rows[0]['class']
        assert pairs[3][1] == 'NL91 ABNA 0417 1643 00'
        copies = {b['data-copy']: b for b in doc.select('main dl.bank-details button.copy-btn')}
        assert set(copies) == {code, '23.00', 'NL91ABNA0417164300'}
        for button in copies.values():
            assert button['type'] == 'button'
            assert button.has_attr('hidden')  # shown by copy.js only
            assert button['aria-label'].startswith('Copy')
        scripts = [s['src'] for s in doc.select('script[type="module"]')]
        assert any('shop/js/copy' in src for src in scripts)
        assert not doc.select('main .row .col-md-6, main .dl-horizontal')

    def test_a_started_payment_offers_another_method_in_plain_words(self):
        doc = self.pending_bank_transfer()
        other = doc.select_one('main .order-state a.btn-outline')
        assert other.get_text(strip=True) == 'Choose another payment method'
        assert other['href'] == self.order_url('pay/change')
        assert 'Re-try' not in doc.select_one('main .order-state').get_text()

    def test_choose_another_payment_method_is_translated(self):
        from django.utils import translation
        expected = {
            'nl': 'Selecteer een andere betalingsmethode',
            'nl-informal': 'Selecteer een andere betalingsmethode',
            'de': 'Andere Zahlungsmethode wählen',
            'de-informal': 'Andere Zahlungsmethode wählen',
        }
        for lang, text in expected.items():
            with translation.override(lang):
                assert translation.gettext('Choose another payment method') == text, lang

    def test_bank_transfer_details_show_their_qr_code_without_scripts(self):
        doc = self.pending_bank_transfer()
        figure = doc.select_one('main .order-state figure.qr-code')
        assert figure.select_one('svg')
        assert not doc.select('main script[type="application/json"]')

    def test_bank_transfer_choice_on_change_payment_shows_the_account_as_a_table(self):
        self.bank_account()
        self.event.settings.set('payment_banktransfer__enabled', True)
        # Further details saved empty in one language: nothing to show.
        self.event.settings.set('payment_banktransfer_bank_details', LazyI18nString({'en': None}))
        doc = self.page(self.order_url('pay/change'))
        form = doc.select_one('main #payment_banktransfer')
        rows = form.select('dl.bank-details > div')
        assert [r.dt.get_text(strip=True) for r in rows] == ['Reference code', 'Account holder', 'IBAN', 'BIC', 'Bank']
        assert rows[0].dd.get_text(strip=True).endswith(self.order.code)
        assert 'bank-row-key' in rows[0]['class']
        assert rows[2].dd.get_text(strip=True) == 'NL91 ABNA 0417 1643 00'
        # The buyer pays from the next page, which has the amount and the copy buttons.
        assert not form.select('.dl-horizontal, [data-toggle], button')
        assert 'None' not in form.get_text()

    def test_bank_transfer_choice_before_the_order_exists_shows_no_account(self):
        # At checkout (the payment step and the confirmation) the order is
        # not placed yet: one sentence, and the account only once it is.
        from django.test import RequestFactory

        from pretix.plugins.banktransfer.payment import BankTransfer
        self.bank_account()
        self.event.settings.set('payment_banktransfer_bank_details', LazyI18nString({'en': 'Mention your name.'}))
        provider = BankTransfer(self.event)
        request = RequestFactory().get('/')
        for html in (provider.payment_form_render(request, total=Decimal('23.00')),
                     provider.checkout_confirm_render(request)):
            doc = BeautifulSoup(html, 'lxml')
            text = doc.get_text(' ', strip=True)
            assert doc.select_one('dl.bank-details') is None
            assert 'NL91' not in text and 'Example Foundation' not in text and 'Mention your name' not in text
            assert text == ('After completing your purchase, we will ask you to transfer the money to our bank '
                            'account, using a personal reference code.')

    def test_bank_transfer_choice_before_the_order_exists_in_informal_dutch(self):
        # pretix's informal Dutch had the long sentence's "the following bank
        # account number" here, with no account under it.
        from django.test import RequestFactory
        from django.utils import translation

        from pretix.plugins.banktransfer.payment import BankTransfer
        self.bank_account()
        with translation.override('nl-informal'):
            html = BankTransfer(self.event).payment_form_render(RequestFactory().get('/'), total=Decimal('23.00'))
        text = BeautifulSoup(html, 'lxml').get_text(' ', strip=True)
        assert 'onze bankrekening' in text and 'volgende' not in text

    def test_combined_download_stands_under_the_tickets(self):
        self.set_status(Order.STATUS_PAID)
        self.event.plugins += ',pretix.plugins.ticketoutputpdf'
        self.event.save()
        self.event.settings.set('ticketoutput_pdf__enabled', True)
        with scopes_disabled():
            OrderPosition.objects.create(order=self.order, item=self.ticket, variation=None, price=Decimal("23"),
                                         positionid=3)
        doc = self.page(self.order_url())
        rows = doc.select_one('main section.rows[aria-label="Tickets"]')
        form = rows.find_next_sibling()
        assert form.name == 'form' and 'download-btn-form' in form['class']
        assert form['action'].endswith('/download/pdf')
        assert form.select_one('button.btn-outline').get_text(strip=True) == 'Download tickets (PDF)'
        # The order's buttons at the bottom no longer hold it.
        assert not doc.select('main .order-actions form.download-btn-form')
        assert 'Change details' in doc.select_one('main .order-actions').get_text()

    def test_order_actions_are_buttons(self):
        self.event.settings.set('cancel_allow_user', True)
        doc = self.page(self.order_url())
        actions = doc.select_one('main .order-actions')
        buttons = {b.get_text(strip=True): b for b in actions.select('a, button')}
        assert {'Change details', 'Cancel order'} <= set(buttons)
        for button in buttons.values():
            assert 'btn-outline' in button['class'], button
        assert 'btn-danger' in buttons['Cancel order']['class']
        assert not doc.select('main div.actions')

    def test_position_actions_are_buttons(self):
        # pretix offers an attendee their own changes only in this mode.
        self.event.settings.set('allow_modifications', 'attendee')
        position = '%sticket/%s/%d/%s/' % (self.base(), self.order.code, self.ticket_pos.positionid,
                                           self.ticket_pos.web_secret)
        doc = self.page(position)
        buttons = doc.select('main .order-actions a')
        assert [b.get_text(strip=True) for b in buttons] == ['Change details']
        assert all('btn-outline' in b['class'] for b in buttons)
