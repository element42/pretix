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

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.translation import gettext, gettext_lazy as _
from django.views import View
from django.views.generic import FormView, TemplateView

from pretix.base.services.locking import LockTimeoutException
from pretix.base.services.orders import OrderError, error_messages
from pretix.control.permissions import EventPermissionRequiredMixin
from pretix.control.views.event import EventSettingsViewMixin
from pretix.presale.views import EventViewMixin
from pretix.presale.views.order import OrderDetailMixin

from .forms import ResaleSettingsForm
from .models import ResaleOffer
from .services import offers
from .settings import resale_map

PLACEHOLDER = '{resale_note}'


def _texts(event, key):
    """The setting's text in each of the event's languages."""
    value = getattr(event.settings, key)
    return [str(value.localize(lang)) if hasattr(value, 'localize') else str(value)
            for lang in event.settings.locales]


def warnings(event):
    """What is amiss with the saved settings, without blocking a save."""
    result = []
    if any(PLACEHOLDER not in text
           for key in ('mail_text_order_placed', 'mail_text_order_paid') for text in _texts(event, key)):
        result.append(gettext("The order placed and order paid emails do not contain {resale_note}."))
    if event.settings.payment_term_mode != 'minutes' or not event.settings.payment_term_expire_automatically:
        result.append(gettext("Unpaid resale orders hold a ticket until they expire. Set the payment term in "
                              "minutes and turn on automatic expiry."))
    # Resale product to its ticket types.
    tickets = {}
    for ticket, resale in resale_map(event).items():
        if ticket != resale:
            tickets.setdefault(resale, set()).add(ticket)
    names = {i.pk: i.name for i in event.items.filter(pk__in=set(tickets) | {t for ts in tickets.values() for t in ts})}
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
