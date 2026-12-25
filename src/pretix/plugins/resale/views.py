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
"""The resale plugin's pages."""
import json
import logging
import re
import sys
from decimal import Decimal

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.html import format_html
from django.utils.timezone import now
from django.utils.translation import gettext, gettext_lazy as _
from django.views import View
from django.views.generic import FormView, TemplateView

from pretix.base.i18n import get_language_without_region
from pretix.base.models import CartPosition, Event, InvoiceAddress
from pretix.base.models.orders import CheckoutSession
from pretix.base.services.cart import (
    CartError, CartManager, error_messages as cart_errors,
)
from pretix.base.services.locking import LockTimeoutException
from pretix.base.services.orders import OrderError, error_messages
from pretix.base.services.pricing import apply_rounding, get_price
from pretix.base.settings import DEFAULTS
from pretix.base.signals import order_fee_calculation
from pretix.control.permissions import EventPermissionRequiredMixin
from pretix.control.views.event import EventSettingsViewMixin
from pretix.helpers.database import OF_SELF
from pretix.helpers.ratelimit import rate_limit
from pretix.multidomain.urlreverse import eventreverse
from pretix.plugins.preregistration.views import client_network
from pretix.presale.views import EventViewMixin
from pretix.presale.views.cart import (
    cart_sales_channel_identifier, generate_cart_id, get_or_create_cart_id,
    start_cart_in_sales_channel,
)
from pretix.presale.views.order import OrderDetailMixin
from pretix.presale.views.robots import NoSearchIndexViewMixin

from .channels import ensure_channel
from .forms import EXPIRED, AlertForm, ResaleSettingsForm, new_stamp
from .models import ResaleAlert, ResaleOffer
from .services import offers
from .settings import MAIL_ALERT_SET, resale_item_ids, resale_map, window
from .signals import alert_stored

logger = logging.getLogger(__name__)

PLACEHOLDER = '{resale_note}'


def _texts(event, key):
    """The setting's text in each of the event's languages."""
    value = getattr(event.settings, key)
    return [str(value.localize(lang)) if hasattr(value, 'localize') else str(value)
            for lang in event.settings.locales]


def _setting_label(key):
    """The field's label as pretix's settings show it: a catalogue may name
    it otherwise than another in the same language."""
    return DEFAULTS[key]['form_kwargs']['label']


def warnings(event):
    """What is amiss with the saved settings, without blocking a save."""
    result = []
    if any(PLACEHOLDER not in text
           for key in ('mail_text_order_placed', 'mail_text_order_paid') for text in _texts(event, key)):
        result.append(gettext("The order placed and order paid emails do not contain {resale_note}."))
    if event.settings.payment_term_mode != 'minutes' or not event.settings.payment_term_expire_automatically:
        result.append(gettext("Unpaid resale orders hold a ticket until they expire. Set the payment term in "
                              "minutes and turn on automatic expiry."))
    if event.settings.get('payment_term_expire_delay_days', as_type=int):
        result.append(gettext("Unpaid resale orders hold a ticket for days longer: set \"{delay}\" to 0.").format(
            delay=_setting_label('payment_term_expire_delay_days')))
    if offers.shop_sale_end(event) < window(event)[1]:
        result.append(gettext("Resale closes before its window ends: \"{sale_end}\" or \"{last_payment}\" is earlier, "
                              "and from then on tickets can be neither offered nor bought.").format(
            sale_end=Event._meta.get_field('presale_end').verbose_name,
            last_payment=_setting_label('payment_term_last')))
    # Resale product to its ticket types.
    tickets = {}
    for ticket, resale in resale_map(event).items():
        if ticket != resale:
            tickets.setdefault(resale, set()).add(ticket)
    names = {i.pk: i.name for i in event.items.filter(pk__in=set(tickets) | {t for ts in tickets.values() for t in ts})}
    for product in event.items.filter(pk__in=set(tickets)):
        # Changed since the settings were saved, which refuse both: the page then sells none.
        if not offers.resale_only(product):
            result.append(gettext("{product} must be sold only in the resale channel.").format(product=product.name))
        if not any(offers.is_own_quota(q, product) for q in product.quotas.all()):
            result.append(gettext("{product} needs a quota of its own, used by no other product.").format(
                product=product.name))
    for checkin_list in event.checkin_lists.filter(all_products=False).order_by('name', 'pk'):
        included = {i.pk for i in checkin_list.limit_products.all()}
        for resale, ts in sorted(tickets.items()):
            if resale in names and ts & included and resale not in included:
                result.append(gettext("Check-in list {list} does not include {product}.").format(
                    list=checkin_list.name, product=names[resale]))
    return result


class SettingsView(EventSettingsViewMixin, EventPermissionRequiredMixin, FormView):
    form_class = ResaleSettingsForm
    template_name = 'pretixplugins/resale/settings.html'
    permission = 'event.settings.general:write'

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['obj'] = self.request.event
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['warnings'] = warnings(self.request.event) if self.request.event.settings.resale_enabled else []
        return ctx

    def form_valid(self, form):
        form.save()
        data = {k: str(form.cleaned_data[k]) for k in form.changed_data if not k.startswith('tickets_')}
        if any(k.startswith('tickets_') for k in form.changed_data):
            data['resale_map'] = json.loads(self.request.event.settings.resale_map)
        self.request.event.log_action('pretix.event.settings', user=self.request.user, data=data)
        messages.success(self.request, _('Your changes have been saved.'))
        return redirect(self.get_success_url())

    def form_invalid(self, form):
        messages.error(self.request, _('We could not save your changes. See below for details.'))
        return super().form_invalid(form)

    def get_success_url(self):
        return reverse('plugins:resale:settings', kwargs={
            'organizer': self.request.event.organizer.slug,
            'event': self.request.event.slug,
        })


class _PositionMixin(EventViewMixin, OrderDetailMixin):
    """A ticket of an order reached through the order's secret, as the
    order page is."""

    @cached_property
    def position(self):
        position = self.order.positions.select_related('item', 'variation').filter(
            positionid=self.kwargs['position'],
        ).first()
        if position is None:
            raise Http404(_('Unknown order code or not authorized to access this order.'))
        return position


class OfferView(_PositionMixin, TemplateView):
    """The offer's confirmation (GET) and the offer itself (POST)."""
    template_name = 'pretixplugins/resale/offer.html'

    def get(self, request, *args, **kwargs):
        if not offers.can_offer(self.position):
            messages.error(request, offers.CANNOT_OFFER)
            return redirect(self.get_order_url())
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        settings = self.request.event.settings
        ctx.update({
            'order': self.order,
            'position': self.position,
            'ticket': offers.ticket_label(self.position),
            'refund_amount': self.position.price - settings.resale_charge,
            'charge': settings.resale_charge,
            'days': settings.resale_grace_days,
        })
        return ctx

    def post(self, request, *args, **kwargs):
        try:
            offers.offer(self.position)
        except OrderError as e:
            messages.error(request, str(e))
        except LockTimeoutException:
            messages.error(request, error_messages['busy'])
        else:
            messages.success(request, _('Your ticket is now offered for resale.'))
        return redirect(self.get_order_url())


class WithdrawView(_PositionMixin, View):
    """Withdraws the ticket's open offer (POST)."""
    http_method_names = ['post']

    def post(self, request, *args, **kwargs):
        offer = ResaleOffer.objects.filter(position=self.position, state=ResaleOffer.STATE_OFFERED).first()
        if offer is None:
            messages.error(request, offers.NOT_OFFERED)
            return redirect(self.get_order_url())
        try:
            offers.withdraw(offer)
        except OrderError as e:
            messages.error(request, str(e))
        except LockTimeoutException:
            messages.error(request, error_messages['busy'])
        else:
            messages.success(request, _('Your ticket is no longer offered for resale.'))
        return redirect(self.get_order_url())


CLOSED = _('Resale is closed.')
NOTHING_FREE = _('There are not enough of these tickets free any more. Please choose again.')

# Alerts set per IP address and event in an hour, as preregistration's sign-ups.
ALERTS_PER_IP = 5
ALERT_WINDOW = 3600
ALERT_MAIL_WINDOW = 86400


def _listed_items(event):
    """The resale products the page lists, in the shop's order. A product
    with variations is left out: a ticket is resold as the product it was
    bought as."""
    ids = resale_item_ids(event)
    if not ids:
        return []
    items = event.items.filter(pk__in=ids, active=True).select_related('tax_rule').prefetch_related(
        'variations',
    ).order_by('category__position', 'category_id', 'position', 'name')
    return [i for i in items if not i.variations.all()]


def _on_sale(item):
    """Whether the product's own availability dates allow a sale now."""
    return not (
        (item.available_from and item.available_from > now()) or
        (item.available_until and item.available_until < now())
    )


def _max_per_order(event, item, channel):
    """How many of the product one order may hold in the channel, as the shop's stepper limits it."""
    if channel.type_instance.unlimited_items_per_order:
        return sys.maxsize
    return item.max_per_order or int(event.settings.max_items_per_order)


def _service_fee(request, item, taxed, net):
    """The fees an order of one ticket of the product is charged, net or
    gross as the price is shown. They come from `order_fee_calculation`, as
    pretix computes an order's (pretix_servicefees among the receivers), since
    it takes the positions it is given; the cart's signal reads the visitor's
    own cart instead."""
    event = request.event
    address = InvoiceAddress()
    position = CartPosition(
        event=event, item=item, price=taxed.gross, tax_rate=taxed.rate, tax_code=taxed.code,
    )
    fees = []
    for _receiver, response in order_fee_calculation.send(
        sender=event, invoice_address=address, total=position.gross_price_before_rounding,
        payment_requests=[], meta_info={}, positions=[position], gift_cards=[],
    ):
        if response:
            fees += response
    for fee in fees:
        fee._calculate_tax(invoice_address=address, event=event)
        if fee.tax_rule and not fee.tax_rule.pk:
            fee.tax_rule = None
    # The rounding the order applies to its lines, as `_apply_rounding_and_fees` does.
    apply_rounding(event.settings.tax_rounding, address, event.currency, [position, *fees])
    return sum((fee.net_value if net else fee.value for fee in fees), Decimal('0.00'))


class _ResaleMixin(NoSearchIndexViewMixin, EventViewMixin):
    @cached_property
    def is_open(self):
        return offers.page_open(self.request.event)

    def web_cart_would_be_replaced(self):
        """Whether the visitor's current cart holds positions of the shop's
        own channel, which a resale ticket replaces."""
        cart_id = get_or_create_cart_id(self.request, create=False)
        if not cart_id or cart_sales_channel_identifier(self.request) not in (None, 'web'):
            return False
        return CartPosition.objects.filter(event=self.request.event, cart_id=cart_id).exists()


class ResalePageView(_ResaleMixin, TemplateView):
    """The resale page: the event's head, each resale product with its price
    and the service fee, a stepper for each one that can be bought, and the
    alert pop-up while one cannot. Viewing it leaves the visitor's cart
    alone."""
    template_name = 'pretixplugins/resale/page.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        event = self.request.event
        ctx['ev'] = event
        ctx['closed'] = not self.is_open
        ctx['rows'] = []
        if self.is_open:
            net = event.settings.display_net_prices
            channel = ensure_channel(event.organizer)
            for item in _listed_items(event):
                taxed = get_price(item)
                fee = _service_fee(self.request, item, taxed, net)
                free = offers.free_count(item)
                buyable = _buyable(item, free)
                ctx['rows'].append({
                    'item': item,
                    'name': item.name,
                    'description': item.description,
                    'price': taxed.net if net else taxed.gross,
                    'fee': fee,
                    'free': free,
                    'buyable': buyable,
                    'max': min(free, _max_per_order(event, item, channel)) if buyable else 0,
                })
            ctx['any_buyable'] = any(row['buyable'] for row in ctx['rows'])
            ctx['replaces_cart'] = self.web_cart_would_be_replaced()
            ctx['sold'] = ResaleOffer.objects.filter(event=event, state__in=offers.HANDED_OVER).count()
            ctx['wanted'] = ResaleAlert.objects.filter(event=event, items__isnull=False).distinct().count()
            ctx['reservation_minutes'] = event.settings.reservation_time
            if not all(row['buyable'] for row in ctx['rows']):
                ctx.update(self.alert_context(ctx['rows']))
                ctx['alert_open'] = 'alert' in self.request.GET
            # The done state, shown once: popped only here, where the page
            # shows it, so a page closed meanwhile keeps it for later.
            done = self.request.session.pop(_done_key(event), None)
            if done is not None:
                ctx['alert_done'] = format_html('<b>{}</b>', done)
                ctx['alert_open'] = True
        return ctx

    def alert_context(self, rows, form=None, stamp=None):
        """The alert form's products, ticked as posted, else those not
        buyable, its time stamp and its errors."""
        posted = form.data.getlist('items') if form is not None else None
        if form is None:
            form = AlertForm(item_ids=[row['item'].pk for row in rows], event=self.request.event)
        return {
            'alert_form': form,
            'alert_stamp': stamp or new_stamp(),
            'alert_rows': [{
                'item': row['item'], 'name': row['name'], 'free': row['free'], 'buyable': row['buyable'],
                'checked': str(row['item'].pk) in posted if posted is not None else not row['buyable'],
            } for row in rows],
        }

    def _form_again(self, form, stamp, error=None):
        """The page with the alert pop-up open on the posted form."""
        if error:
            form.add_error(None, error)
        ctx = self.get_context_data(**self.kwargs)
        ctx.update(self.alert_context(ctx['rows'], form, stamp))
        ctx['alert_open'] = True
        return self.render_to_response(ctx)

    def _done(self, email):
        """The pop-up's done state with the posted address, after a redirect,
        for a sign-up stored or refused alike."""
        self.request.session[_done_key(self.request.event)] = (email or '').strip()[:254]
        return redirect(eventreverse(self.request.event, 'plugins:resale:page'))

    def post(self, request, *args, **kwargs):
        """The alert form. Its checks, in order: the honeypot, the time
        stamp, the fields, the rate limit; then the alert is stored. A post
        that trips the honeypot, comes too fast or hits the rate limit gets
        the same done state as one that is stored, and nothing is stored."""
        event = request.event
        if not self.is_open:
            messages.error(request, CLOSED)
            return redirect(eventreverse(event, 'plugins:resale:page'))
        items = _listed_items(event)
        if all(_buyable(i) for i in items):
            # The page shows no form while every product can be bought.
            return redirect(eventreverse(event, 'plugins:resale:page'))
        form = AlertForm(request.POST, item_ids=[i.pk for i in items], event=event)
        email = form.data.get('email', '')
        if form.data.get('website'):
            return self._done(email)
        state = form.stamp_state()
        if state == 'expired':
            return self._form_again(form, new_stamp(backdated=True), EXPIRED)
        if state == 'young':
            return self._done(email)
        if not form.is_valid():
            return self._form_again(form, form.data.get('started'))
        network = client_network(request)
        if network and rate_limit('resale_alert', event.pk, network,
                                  max_num=ALERTS_PER_IP, expire_time=ALERT_WINDOW):
            return self._done(email)
        chosen = {int(pk) for pk in form.cleaned_data['items']}
        alert, products = store_alert(event, form.cleaned_data['email'], [i for i in items if i.pk in chosen])
        # Anyone can post any address, so an address gets this email once a day at most; the page says the same.
        if not rate_limit('resale_alert_mail', event.pk, alert.email, max_num=1, expire_time=ALERT_MAIL_WINDOW):
            offers.send_alert_mail(alert, MAIL_ALERT_SET, products)
        locale = get_language_without_region()
        data = form.extra_data()
        transaction.on_commit(lambda: _send_alert_stored(event, alert.email, locale, data))
        return self._done(email)


def _done_key(event):
    return 'resale_alert_done_%d' % event.pk


def _buyable(item, free=None):
    """Whether a ticket of the resale product can be bought now: one is free
    and the product's own dates allow a sale. Everything not buyable is
    "unavailable": sold out on the page, ticked in the alert pop-up."""
    if free is None:
        free = offers.free_count(item)
    return free > 0 and _on_sale(item)


def _send_alert_stored(event, email, locale, data):
    for receiver, response in alert_stored.send_robust(event, email=email, locale=locale, data=data):
        if isinstance(response, Exception):
            logger.error('A receiver of alert_stored failed: %r', response, exc_info=response)


def store_alert(event, email, items):
    """Adds the products to the address's alert, creating it: one alert per
    address. Returns the alert and every product it covers now. Under the
    alert's lock, so one being deleted (stopped, or left without products by
    a purchase) is made anew rather than lost."""
    email = ResaleAlert.normalize_email(email)
    while True:
        with transaction.atomic():
            alert, _created = ResaleAlert.objects.get_or_create(
                event=event, email=email, defaults={'locale': get_language_without_region()},
            )
            alert = ResaleAlert.objects.select_for_update(of=OF_SELF).filter(pk=alert.pk).first()
            if alert is not None:
                alert.items.add(*items)
                return alert, list(alert.items.order_by('position', 'pk'))


class AlertStopView(NoSearchIndexViewMixin, EventViewMixin, TemplateView):
    """The stop link of an alert: a page with a button (GET deletes nothing,
    as a mail scanner opens links), whose POST deletes the alert."""
    template_name = 'pretixplugins/resale/stop.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['stopped'] = False
        return ctx

    def alert(self):
        alert = ResaleAlert.objects.filter(event=self.request.event, token=self.kwargs['token']).first()
        if alert is None:
            raise Http404()
        return alert

    def get(self, request, *args, **kwargs):
        self.alert()
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        ResaleAlert.delete_all(ResaleAlert.objects.filter(pk=self.alert().pk))
        ctx = self.get_context_data(**kwargs)
        ctx['stopped'] = True
        return self.render_to_response(ctx)


class ResaleAddView(_ResaleMixin, View):
    """"Proceed to checkout" (POST): starts a cart in the resale channel with the chosen
    number of places of each product, in one cart call, and leads to the
    checkout. The visitor's cart is replaced only once the new one holds the
    tickets; when that fails it is left as it was."""
    http_method_names = ['post']

    def _back(self, message=None, level=messages.ERROR):
        if message:
            messages.add_message(self.request, level, message)
        return redirect(eventreverse(self.request.event, 'plugins:resale:page'))

    def _counts(self, items):
        """The chosen count per listed product, from the page's fields."""
        counts = {}
        for item in items:
            value = self.request.POST.get('item_%d' % item.pk, '').strip()
            if not value:
                continue
            if re.fullmatch(r'-[0-9]+', value):
                raise CartError(_('Please enter positive numbers only.'))
            if not re.fullmatch(r'[0-9]+', value):
                raise CartError(_('Please enter numbers only.'))
            count = int(value)
            if count:
                counts[item] = count
        return counts

    def post(self, request, *args, **kwargs):
        event = request.event
        if not self.is_open:
            return self._back(CLOSED)
        try:
            counts = self._counts(_listed_items(event))
        except CartError as e:
            return self._back(str(e))
        if not counts:
            return self._back(cart_errors['empty'], messages.WARNING)
        for item, count in counts.items():
            if not _on_sale(item) or count > offers.free_count(item):
                return self._back(NOTHING_FREE)
        channel = ensure_channel(event.organizer)
        # Filled under an ID of its own, which becomes the visitor's cart
        # once it holds the tickets.
        filled_id = generate_cart_id(request)
        try:
            manager = CartManager(event=event, cart_id=filled_id, sales_channel=channel)
            manager.add_new_items([{
                'item': item.pk, 'variation': None, 'count': count, 'price': '', 'voucher': None,
                'subevent': None,
            } for item, count in counts.items()])
            manager.commit()
        except (CartError, LockTimeoutException) as e:
            # A commit that fails can leave some positions.
            positions = CartPosition.objects.filter(event=event, cart_id=filled_id)
            positions.filter(addon_to__isnull=False).delete()
            positions.delete()
            CheckoutSession.objects.filter(event=event, cart_id=filled_id).delete()
            return self._back(error_messages['busy'] if isinstance(e, LockTimeoutException) else str(e))
        with transaction.atomic():
            cart_id = start_cart_in_sales_channel(request, channel)
            for model in (CartPosition, CheckoutSession):
                model.objects.filter(event=event, cart_id=filled_id).update(cart_id=cart_id)
        return redirect(eventreverse(event, 'presale:event.checkout.start'))
