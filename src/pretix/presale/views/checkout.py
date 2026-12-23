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
from urllib.parse import quote, urlencode

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import SuspiciousOperation
from django.http import Http404
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views.generic import View

from pretix.base.models import Voucher
from pretix.base.services.cart import (
    CartError, error_messages as cart_error_messages,
)
from pretix.base.signals import validate_cart
from pretix.base.timemachine import time_machine_now
from pretix.base.views.tasks import AsyncAction
from pretix.helpers.http import redirect_to_url
from pretix.multidomain.urlreverse import eventreverse
from pretix.presale.checkoutflow import get_checkout_flow, order_url
from pretix.presale.views import (
    allow_frame_if_namespaced, cart_exists, get_cart,
    iframe_entry_view_wrapper, release_expired_cart,
)
from pretix.presale.views.cart import ordered_from_cart


@method_decorator(allow_frame_if_namespaced, 'dispatch')
@method_decorator(iframe_entry_view_wrapper, 'dispatch')
class CheckoutView(View):

    def get_index_url(self, request):
        kwargs = {}
        if 'cart_namespace' in self.kwargs:
            kwargs['cart_namespace'] = self.kwargs['cart_namespace']
        return eventreverse(self.request.event, 'presale:event.index', kwargs=kwargs) + '?require_cookie=true'

    def dispatch(self, request, *args, **kwargs):
        self.request = request

        is_asyncaction_call = (
            request.method == "GET" and
            'async_id' in request.GET and
            settings.HAS_CELERY
        )
        # Page loads release an expired basket; a form sent from an older
        # page keeps pretix's re-check of an expired basket at confirm.
        if request.method == "GET" and not is_asyncaction_call and release_expired_cart(request):
            return self.redirect(self.get_index_url(self.request))
        if not cart_exists(request) and not is_asyncaction_call:
            # The button that placed the order was pressed again: its page leads to the order.
            order = ordered_from_cart(request) if request.method == "POST" else None
            if order:
                return redirect_to_url(order_url(request.event, order))
            messages.error(request, _("Your cart is empty"))
            return self.redirect(self.get_index_url(self.request))

        refusal = None if request.event.presale_is_running else self._refusal_before_start(request, is_asyncaction_call)
        if refusal:
            messages.error(request, refusal)
            return self.redirect(self.get_index_url(self.request))

        cart_error = None
        try:
            validate_cart.send(sender=self.request.event, positions=get_cart(request))
        except CartError as e:
            cart_error = e

        flow = request._checkout_flow = get_checkout_flow(self.request.event)
        previous_step = None
        for step in flow:
            if not step.is_applicable(request):
                continue
            if step.requires_valid_cart and cart_error:
                messages.error(request, str(cart_error))
                return self.redirect(previous_step.get_step_url(request) if previous_step else self.get_index_url(request))

            if 'step' not in kwargs:
                utm_params = {k: v for k, v in request.GET.items() if k.startswith("utm_")}
                return self.redirect(step.get_step_url(request) + '?' + urlencode(utm_params))
            is_selected = (step.identifier == kwargs.get('step', ''))

            if not is_asyncaction_call and not is_selected and not step.is_completed(request, warn=not is_selected):
                return self.redirect(step.get_step_url(request))
            if is_selected:
                if is_asyncaction_call and not isinstance(step, AsyncAction):
                    # This could be used to circumvent validation otherwise
                    raise SuspiciousOperation("Received ?async_id for a step that is not an AsyncAction")
                if request.method.lower() in self.http_method_names:
                    handler = getattr(step, request.method.lower(), self.http_method_not_allowed)
                else:
                    handler = self.http_method_not_allowed
                return handler(request)
            else:
                previous_step = step
                step.c_is_before = True
                step.c_resolved_url = step.get_step_url(request) + '?dir=prev'
        raise Http404()

    @staticmethod
    def _refusal_before_start(request, is_asyncaction_call):
        """
        Outside the sale period, the message that refuses the checkout, or None. Before the
        sale start, a cart whose every main line carries a voucher that allows it may check
        out, and a used-up or expired one says so. A task's result is let through: the task
        placed the order, which checked the dates itself, and emptied the cart.
        """
        closed = _("The booking period for this event is over or has not yet started.")
        if request.event.presale_has_ended:
            return closed
        if is_asyncaction_call:
            return None
        vouchers = [p.voucher for p in get_cart(request) if not p.addon_to_id]
        refusal = Voucher.presale_start_refusal(vouchers, time_machine_now()) if vouchers else 'not_started'
        if refusal is None:
            return None
        return closed if refusal == 'not_started' else cart_error_messages[refusal]

    def redirect(self, url):
        if 'cart_id' in self.request.GET:
            url += ('&' if '?' in url else '?') + 'cart_id=' + quote(self.request.GET.get('cart_id'))
        return redirect_to_url(url)
