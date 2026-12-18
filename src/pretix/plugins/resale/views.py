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
from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import TemplateView

from pretix.base.services.locking import LockTimeoutException
from pretix.base.services.orders import OrderError, error_messages
from pretix.presale.views import EventViewMixin
from pretix.presale.views.order import OrderDetailMixin

from .models import ResaleOffer
from .services import offers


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
