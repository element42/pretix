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
import ipaddress

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models.functions import Lower
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django.views import View

from pretix.base.i18n import get_language_without_region
from pretix.base.models import Event
from pretix.control.views.event import (
    EventSettingsFormView, EventSettingsViewMixin,
)
from pretix.helpers.ratelimit import _get_ip, rate_limit
from pretix.multidomain.urlreverse import eventreverse

from .forms import SESSION_KEY, PreregistrationSettingsForm, SignupForm
from .models import Preregistration
from .settings import phase, setting

CONFIRMED = _("You are signed up. We will email you a personal link before the public sale.")
CLOSED = _("Signing up has closed.")

# Sign-ups per IP address and event in an hour: a household behind one
# address can sign up a few people.
SIGNUPS_PER_IP = 5
SIGNUP_WINDOW = 3600


def client_network(request):
    """What the rate limit counts per: the visitor's address, or for IPv6 its
    /64, which one visitor holds whole. None when pretix cannot tell the
    address, as its own rate limit then does not limit."""
    ip = _get_ip(request)
    if ip is None:
        return None
    address = ipaddress.ip_address(ip)
    # An IPv4 visitor behind a dual-stack socket comes as ::ffff:a.b.c.d.
    if address.version == 6 and address.ipv4_mapped:
        return str(address.ipv4_mapped)
    if address.version == 6:
        return str(ipaddress.ip_network((address, 64), strict=False))
    return ip


class PreregistrationSettings(EventSettingsViewMixin, EventSettingsFormView):
    model = Event
    form_class = PreregistrationSettingsForm
    template_name = 'pretixplugins/preregistration/settings.html'
    permission = 'event.settings.general:write'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        event = self.request.event
        # The saved quota, not a posted one: after a refused save the page shows
        # what the links are for now.
        pk = setting(event, 'quota')
        quota = event.quotas.filter(pk=pk).first() if pk else None
        ctx['quota'] = quota
        ctx['quota_items'] = list(quota.items.order_by('position', 'pk')) if quota else []
        ctx['links_sent'] = ctx['form'].links_sent
        return ctx

    def get_success_url(self) -> str:
        return reverse('plugins:preregistration:settings', kwargs={
            'organizer': self.request.event.organizer.slug,
            'event': self.request.event.slug,
        })


class SignupView(View):
    """The sign-up block's POST. It goes back to the event page with a message, and
    never says whether the address was new: a sign-up that trips the honeypot or
    the rate limit gets the same confirmation, and nothing is stored. A refused
    address goes back to the block, which shows it with its error at the field.
    Only a new address counts towards the limit."""
    http_method_names = ['post']

    def post(self, request, *args, **kwargs):
        event = request.event
        back = redirect(eventreverse(event, 'presale:event.index'))
        form = SignupForm(request.POST)
        if form.data.get('website'):
            messages.success(request, CONFIRMED)
            return back
        if phase(event, now()) != 'signup':
            messages.error(request, CLOSED)
            return back
        if not form.is_valid():
            # No longer than an address can be (RFC 5321's 254).
            request.session[SESSION_KEY] = {'event': event.pk, 'email': form.data.get('email', '')[:254]}
            return back
        email = Preregistration.normalize_email(form.cleaned_data['email'])
        # Through lower(email), which the unique index is on.
        if Preregistration.objects.alias(lower_email=Lower('email')).filter(event=event, lower_email=email).exists():
            messages.success(request, CONFIRMED)
            return back
        network = client_network(request)
        if network and rate_limit('preregistration', event.pk, network,
                                  max_num=SIGNUPS_PER_IP, expire_time=SIGNUP_WINDOW):
            messages.success(request, CONFIRMED)
            return back
        try:
            with transaction.atomic():
                Preregistration.objects.create(event=event, email=email, locale=get_language_without_region())
        except IntegrityError:
            # The same address signed up at the same moment: it is signed up.
            pass
        messages.success(request, CONFIRMED)
        return back
