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
from django import forms
from django.dispatch import receiver
from django.utils.html import format_html

from pretix.base.channels import SalesChannelType
from pretix.base.exporter import BaseExporter
from pretix.base.invoicing.transmission import (
    TransmissionProvider, transmission_providers,
)
from pretix.base.models import Invoice, LogEntry
from pretix.base.notifications import Notification, NotificationType
from pretix.base.signals import (
    orderposition_blocked_display, register_data_exporters,
    register_multievent_data_exporters, register_notification_types,
    register_payment_providers, register_sales_channel_types,
    register_ticket_outputs,
)
from pretix.presale.signals import (
    checkout_confirm_page_content, checkout_flow_steps, contact_form_fields,
    front_page_bottom, front_page_top, html_head, item_listing_overrides,
    item_price_note, order_info, order_info_top, order_position_actions,
    position_info, position_info_top, waitinglist_info,
)


@receiver(register_ticket_outputs, dispatch_uid="output_dummy")
def register_ticket_outputs(sender, **kwargs):
    from .ticketoutput import DummyTicketOutput
    return DummyTicketOutput


@receiver(register_payment_providers, dispatch_uid="payment_dummy")
def register_payment_provider(sender, **kwargs):
    from .payment import (
        DummyFullRefundablePaymentProvider,
        DummyPartialRefundablePaymentProvider, DummyPaymentProvider,
    )
    return [DummyPaymentProvider, DummyFullRefundablePaymentProvider, DummyPartialRefundablePaymentProvider]


class DummyOrdersExporter(BaseExporter):
    verbose_name = "Dummy orders"
    identifier = "dummy_orders"


class DummyVoucherExporter(BaseExporter):
    verbose_name = "Dummy orders"
    identifier = "dummy_vouchers"

    @classmethod
    def get_required_event_permission(cls) -> str:
        return "event.vouchers:read"


@receiver(register_data_exporters, dispatch_uid="dummy_exporter_o")
def register_data_exporters_recv_o(sender, **kwargs):
    return DummyOrdersExporter


@receiver(register_data_exporters, dispatch_uid="dummy_exporter_v")
def register_data_exporters_recv_v(sender, **kwargs):
    return DummyVoucherExporter


@receiver(register_multievent_data_exporters, dispatch_uid="dummy_exporter_multi_o")
def register_multievent_data_exporters_recv_o(sender, **kwargs):
    return DummyOrdersExporter


@receiver(register_multievent_data_exporters, dispatch_uid="dummy_exporter_multi_v")
def register_multievent_data_exporters_recv(sender, **kwargs):
    return DummyVoucherExporter


class FoobazSalesChannel(SalesChannelType):
    identifier = "baz"
    verbose_name = "Foobar"
    icon = "home"
    testmode_supported = False


class FoobarSalesChannel(SalesChannelType):
    identifier = "bar"
    verbose_name = "Foobar"
    icon = "home"
    testmode_supported = True
    unlimited_items_per_order = True


@receiver(register_sales_channel_types, dispatch_uid="sc_dummy")
def register_sc(sender, **kwargs):
    return [FoobarSalesChannel, FoobazSalesChannel]


@receiver(html_head, dispatch_uid="dummy_html_head")
def html_head_presale(sender, request=None, **kwargs):
    if getattr(request, 'pci_dss_payment_page', False):
        # No tracking scripts on PCI DSS relevant payment pages
        return ""
    return "<script>alert('BAD TRACKING SCRIPT')</script>"


@transmission_providers.new()
class TestSdiTransmissionProvider(TransmissionProvider):
    identifier = "fatturapa_test"
    type = "it_sdi"
    verbose_name = "FatturaPA Test"

    def is_ready(self, event) -> bool:
        return True

    def is_available(self, event, country, is_business: bool) -> bool:
        return str(country) == "IT"

    def transmit(self, invoice):
        invoice.transmission_status = Invoice.TRANSMISSION_STATUS_COMPLETED
        invoice.save()


@transmission_providers.new()
class TestPeppolTransmissionProvider(TransmissionProvider):
    identifier = "peppol_test"
    type = "peppol"
    verbose_name = "Peppol Test"

    def is_ready(self, event) -> bool:
        return True

    def is_available(self, event, country, is_business: bool) -> bool:
        return is_business

    def transmit(self, invoice):
        invoice.transmission_status = Invoice.TRANSMISSION_STATUS_COMPLETED
        invoice.save()


class OrgLevelTestNotificationType(NotificationType):
    required_permission = "organizer.settings.general:write"  # does not make much sense, just for tests
    is_event_level = False
    action_type = "pretix.organizer.changed"
    verbose_name = "Organizer changed"

    def __init__(self, organizer):
        super().__init__(organizer)

    def build_notification(self, logentry: LogEntry):
        n = Notification(
            event=None,
            organizer=logentry.organizer,
            title="Organizer Changed",
            url="https://example.com"
        )
        n.add_attribute('Organizer', logentry.organizer.name)
        return n


@receiver(register_notification_types, dispatch_uid="testdummy_register_notification_types")
def testdummy_register_notification_types(sender, **kwargs):
    return (
        OrgLevelTestNotificationType(sender)
    )


@receiver(checkout_flow_steps, dispatch_uid="dummy_checkout_step")
def register_checkout_step(sender, **kwargs):
    from pretix.presale.checkoutflow import BaseCheckoutFlowStep

    class DummyExtraStep(BaseCheckoutFlowStep):
        """A plugin's step between payment and confirmation that is never completed."""
        identifier = 'testdummy_extra'
        priority = 500

        def is_applicable(self, request):
            return request.event.settings.get('testdummy_extra_step', as_type=bool, default=False)

        def is_completed(self, request, warn=False):
            return False

    return DummyExtraStep


@receiver(contact_form_fields, dispatch_uid="dummy_contact_form_fields")
def contact_fields(sender, request=None, **kwargs):
    if sender.settings.get('testdummy_contact_field', as_type=bool, default=False):
        fields = {'testdummy_membership': forms.CharField(label='Membership number', required=False)}
        if sender.settings.get('testdummy_contact_checkbox', as_type=bool, default=False):
            fields['testdummy_news'] = forms.BooleanField(label='Keep me posted', required=False)
        return fields
    return {}


@receiver(checkout_confirm_page_content, dispatch_uid="dummy_confirm_page_content")
def confirm_page_content(sender, request=None, **kwargs):
    if sender.settings.get('testdummy_confirm_content', as_type=bool, default=False):
        return 'Test dummy notice'


def _named(item, variation):
    return '%s – %s' % (item.name, variation.value) if variation else str(item.name)


@receiver(item_price_note, dispatch_uid="dummy_item_price_note")
def price_note(sender, request=None, item=None, variation=None, **kwargs):
    if sender.settings.get('testdummy_price_note', as_type=bool, default=False):
        return 'Fee for %s' % _named(item, variation)


@receiver(item_listing_overrides, dispatch_uid="dummy_item_listing_state")
def listing_1_state(sender, request=None, item=None, variation=None, **kwargs):
    if sender.settings.get('testdummy_listing', as_type=bool, default=False):
        return {'state': 'Soon', 'show_price': True}


@receiver(item_listing_overrides, dispatch_uid="dummy_item_listing_price")
def listing_2_price(sender, request=None, item=None, variation=None, **kwargs):
    if sender.settings.get('testdummy_listing', as_type=bool, default=False):
        return {'show_price': False}


@receiver(item_listing_overrides, dispatch_uid="dummy_item_listing_text")
def listing_3_text(sender, request=None, item=None, variation=None, **kwargs):
    # A receiver that answers with something other than a dictionary.
    if sender.settings.get('testdummy_listing_text', as_type=bool, default=False):
        return 'Soon'


@receiver(waitinglist_info, dispatch_uid="dummy_waitinglist_info")
def waiting_info(sender, request=None, item=None, variation=None, **kwargs):
    if sender.settings.get('testdummy_waitinglist_info', as_type=bool, default=False):
        return 'Waiting for %s' % (_named(item, variation) if item else 'any product')


@receiver(front_page_top, dispatch_uid="dummy_front_page_top")
def front_top(sender, request=None, subevent=None, **kwargs):
    if sender.settings.get('testdummy_front_page', as_type=bool, default=False):
        return '<div class="testdummy-front-top"></div>'


@receiver(front_page_bottom, dispatch_uid="dummy_front_page_bottom")
def front_bottom(sender, request=None, subevent=None, **kwargs):
    if sender.settings.get('testdummy_front_page', as_type=bool, default=False):
        return '<div class="testdummy-front-bottom"></div>'


def _order_info(name):
    def receive(sender, **kwargs):
        if sender.settings.get('testdummy_order_info', as_type=bool, default=False):
            return format_html('<div class="testdummy-{}">{}</div>', name, name)
    return receive


for _signal, _name in ((order_info_top, 'order-info-top'), (order_info, 'order-info'),
                       (position_info_top, 'position-info-top'), (position_info, 'position-info')):
    _signal.connect(_order_info(_name), weak=False, dispatch_uid='dummy_%s' % _name)


@receiver(orderposition_blocked_display, dispatch_uid="dummy_orderposition_blocked_display")
def blocked_display(sender, orderposition, block_name, **kwargs):
    if block_name == 'testdummy:resold':
        return 'Resold'


@receiver(order_position_actions, dispatch_uid="dummy_order_position_actions")
def position_actions(sender, order, position, request, **kwargs):
    if sender.settings.get('testdummy_position_actions', as_type=bool, default=False):
        return format_html('<a class="btn-chip testdummy-action" href="#">Act {}</a>', position.positionid)


@receiver(order_position_actions, dispatch_uid="dummy_order_position_actions_raise")
def position_actions_raise(sender, order, position, request, **kwargs):
    if sender.settings.get('testdummy_position_actions_raise', as_type=bool, default=False):
        raise ValueError('testdummy fails on purpose')


@receiver(order_position_actions, dispatch_uid="dummy_order_position_status")
def position_status(sender, order, position, request, **kwargs):
    if sender.settings.get('testdummy_position_status', as_type=bool, default=False):
        return {
            'status': 'Dummy status <%d>' % position.positionid,
            'actions': format_html('<a class="btn-chip testdummy-status-action" href="#">Go</a>'),
            'order_actions': format_html('<a class="btn-outline testdummy-order-action" href="#">Order action</a>'),
        }


@receiver(order_position_actions, dispatch_uid="dummy_order_position_tone")
def position_tone(sender, order, position, request, **kwargs):
    tone = sender.settings.get('testdummy_position_tone', default=None)
    if tone:
        return {'tone': tone}


@receiver(order_position_actions, dispatch_uid="dummy_order_position_second_tone")
def position_second_tone(sender, order, position, request, **kwargs):
    tone = sender.settings.get('testdummy_position_second_tone', default=None)
    if tone:
        return {'tone': tone}
