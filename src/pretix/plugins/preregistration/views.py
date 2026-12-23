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
import csv
import io
import ipaddress
import logging
from datetime import timedelta

from django.conf import settings as django_settings
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models.functions import Lower
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.timezone import now
from django.utils.translation import gettext, gettext_lazy as _
from django.views import View
from django.views.generic import ListView

from pretix.base.i18n import get_language_without_region
from pretix.base.models import Event
from pretix.control.permissions import EventPermissionRequiredMixin
from pretix.control.views import PaginationMixin
from pretix.control.views.event import (
    EventSettingsFormView, EventSettingsViewMixin,
)
from pretix.helpers.ratelimit import _get_ip, rate_limit
from pretix.multidomain.urlreverse import eventreverse

from .checks import problems
from .forms import (
    CONFIRMED_KEY, SESSION_KEY, PreregistrationSettingsForm, SignupForm,
)
from .models import Preregistration
from .pass_ import PLUGIN, _closed, link_mail
from .settings import DELETED, RESENT, phase, setting

CLOSED = _("Signing up has closed.")

# New sign-ups per network and event in an hour. High, as a mobile provider,
# an office or a venue puts many visitors behind one address: it stops a
# script, not a crowd.
SIGNUPS_PER_NETWORK = 100
SIGNUP_WINDOW = 3600

logger = logging.getLogger(__name__)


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
        ctx['signups'] = Preregistration.objects.filter(event=event).count()
        ctx['problems'] = problems(event, now(), quota=quota, sent=ctx['links_sent'])
        ctx.update(links(self.request))
        return ctx

    def get_success_url(self) -> str:
        return reverse('plugins:preregistration:settings', kwargs={
            'organizer': self.request.event.organizer.slug,
            'event': self.request.event.slug,
        })


class SignupView(View):
    """The sign-up block's POST. It goes back to the event page, whose sign-up block
    shows the confirmation above it, and never says whether the address was new: a
    sign-up that trips the honeypot gets the same confirmation (:func:`confirm`),
    and nothing is stored. Above the rate limit every visitor of the network is told
    so at the field, whether their address is known or not. Once signing up has closed, anyone gets pretix's message
    that it has, as the page then has no sign-up block. A refused address goes back
    to the block, which shows it with its error at the field. Only a new address
    counts towards the limit."""
    http_method_names = ['post']

    def post(self, request, *args, **kwargs):
        event = request.event
        back = redirect(eventreverse(event, 'presale:event.index'))
        form = SignupForm(request.POST)
        if phase(event, now()) != 'signup':
            messages.error(request, CLOSED)
            return back
        if form.data.get('website'):
            return confirm(request, event)
        if not form.is_valid():
            return self.refuse(form)
        network = client_network(request)
        # Before the look for the address, whose answer would else differ.
        if network and self.limited(network, SIGNUPS_PER_NETWORK - 1, increase=False):
            return self.refuse(form, too_many=True)
        email = Preregistration.normalize_email(form.cleaned_data['email'])
        # Through lower(email), which the unique index is on.
        if Preregistration.objects.alias(lower_email=Lower('email')).filter(event=event, lower_email=email).exists():
            return confirm(request, event)
        if network and self.limited(network, SIGNUPS_PER_NETWORK):
            return self.refuse(form, too_many=True)
        try:
            with transaction.atomic():
                Preregistration.objects.create(event=event, email=email, locale=get_language_without_region())
        except IntegrityError:
            # The same address signed up at the same moment: it is signed up.
            pass
        return confirm(request, event)

    def limited(self, network, max_num, increase=True):
        return rate_limit('preregistration', self.request.event.pk, network,
                          max_num=max_num, expire_time=SIGNUP_WINDOW, increase=increase)

    def refuse(self, form, too_many=False):
        """Back to the block, which shows the address with its error."""
        request, event = self.request, self.request.event
        # The latest answer counts: a confirmation from another tab goes.
        _drop_confirmation(request, event)
        # No longer than an address can be (RFC 5321's 254).
        refused = {'event': event.pk, 'email': form.data.get('email', '')[:254]}
        if too_many:
            logger.warning('Preregistration for %s: a sign-up was refused, its network reached the limit.', event.slug)
            refused['too_many'] = True
        request.session[SESSION_KEY] = refused
        return redirect(eventreverse(event, 'presale:event.index'))


def _drop_confirmation(request, event):
    confirmed = request.session.get(CONFIRMED_KEY)
    if isinstance(confirmed, list) and event.pk in confirmed:
        request.session[CONFIRMED_KEY] = [pk for pk in confirmed if pk != event.pk]


def confirm(request, event):
    """Back to the event page, at the confirmation above the sign-up block
    (signals.py): the fragment scrolls to it and moves the focus there, so a
    screen reader reads it, as pretix's messages are read in the page's title.
    The latest answer counts: a refused address from another tab goes. The
    session keeps the confirmation of each event signed up for until its page
    shows it."""
    refused = request.session.get(SESSION_KEY)
    if isinstance(refused, dict) and refused.get('event') == event.pk:
        del request.session[SESSION_KEY]
    confirmed = request.session.get(CONFIRMED_KEY)
    confirmed = confirmed if isinstance(confirmed, list) else []
    if event.pk not in confirmed:
        request.session[CONFIRMED_KEY] = confirmed + [event.pk]
    return redirect(eventreverse(event, 'presale:event.index') + '#preregistration-confirmed')


def signups_url(event, page=None):
    url = reverse('plugins:preregistration:signups', kwargs={
        'organizer': event.organizer.slug, 'event': event.slug,
    })
    return url + '?page={}'.format(page) if page else url


def _signups(event):
    return Preregistration.objects.filter(event=event).select_related('voucher', 'mail').order_by('created', 'pk')


def _cell(value):
    """A text cell a spreadsheet will not take as a formula: an email address
    may begin with = + - or @ (CSV injection)."""
    value = str(value)
    return "'" + value if value[:1] in ('=', '+', '-', '@', '\t', '\r') else value


def signups_csv(event):
    """The sign-ups as CSV, with a byte order mark so spreadsheet programs read
    it as UTF-8: address, language, signed up, link sent (the event's time
    zone), voucher code and the tickets bought with it. The column names stay
    English, as a file read by other tools."""
    tz = event.timezone

    def when(dt):
        return dt.astimezone(tz).strftime('%Y-%m-%d %H:%M:%S') if dt else ''

    out = io.StringIO()
    out.write('﻿')
    writer = csv.writer(out)
    writer.writerow(['Email', 'Language', 'Signed up', 'Link sent', 'Voucher code', 'Tickets bought'])
    for s in _signups(event):
        writer.writerow([
            _cell(s.email), _cell(s.locale), when(s.created), when(s.sent),
            s.voucher.code if s.voucher else '', s.voucher.redeemed if s.voucher else 0,
        ])
    return out.getvalue()


# Why a sign-up's link cannot be sent again; None when it can.
NO_LINK = _('This sign-up has no link yet.')
REVOKED = _('Its link was revoked.')
NO_EXPIRY = _('Its link has no expiry, so the email could not say how long it is valid.')
EXPIRES = _('Its link expires within the hour.')
USED_UP = _('Its link has been used for all its tickets.')
SHOP_CLOSED = _('The shop is not open: the event is not live, or its sale has ended.')
JUST_SENT = _('Its link was sent less than a minute ago.')
RESEND_PAUSE = timedelta(minutes=1)


def resend_problem(event, signup, now_dt):
    """Why `signup`'s link cannot be sent again at `now_dt`, or None. A link is
    sent again only while it works: sent, not revoked (its voucher deleted),
    not used up, and valid for at least an hour more, which the email states;
    and only while the shop is live and open."""
    voucher = signup.voucher
    if not signup.sent:
        return NO_LINK
    if voucher is None:
        return REVOKED
    if not voucher.valid_until:
        return NO_EXPIRY
    if voucher.valid_until - now_dt < timedelta(hours=1):
        return EXPIRES
    if voucher.redeemed >= voucher.max_usages:
        return USED_UP
    if not event.live or _closed(event, now_dt):
        return SHOP_CLOSED
    if signup.mail is not None and now_dt - signup.mail.created < RESEND_PAUSE:
        return JUST_SENT
    return None


class PluginActiveMixin:
    """pretix gates only the shop's URLs by the event's plugins: the control
    pages answer 404 on an event without this plugin."""

    def dispatch(self, request, *args, **kwargs):
        if PLUGIN not in request.event.get_plugins():
            raise Http404()
        return super().dispatch(request, *args, **kwargs)


class SignupList(PluginActiveMixin, EventPermissionRequiredMixin, PaginationMixin, ListView):
    """The event's sign-ups, oldest first, beside the settings page."""
    permission = 'event.orders:read'
    template_name = 'pretixplugins/preregistration/signups.html'
    context_object_name = 'signups'
    paginate_by = 100

    def get_queryset(self):
        return _signups(self.request.event)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        request, event = self.request, self.request.event
        ctx.update(links(request))
        ctx['can_change'] = request.user.has_event_permission(
            request.organizer, event, 'event.orders:write', request=request)
        ctx['can_see_mail'] = request.user.has_organizer_permission(
            request.organizer, 'organizer.outgoingmails:read', request=request)
        ctx['can_see_voucher'] = request.user.has_event_permission(
            request.organizer, event, 'event.vouchers:read', request=request)
        now_dt = now()
        names = dict(django_settings.LANGUAGES)
        for s in ctx['signups']:
            s.language = names.get(s.locale, s.locale)
            s.can_resend = resend_problem(event, s, now_dt) is None
            v = s.voucher
            s.expired = bool(v and v.valid_until and v.valid_until <= now_dt)
            s.used_up = bool(v and v.redeemed >= v.max_usages)
        return ctx


class SignupExport(PluginActiveMixin, EventPermissionRequiredMixin, View):
    permission = 'event.orders:read'

    def get(self, request, *args, **kwargs):
        response = HttpResponse(signups_csv(request.event), content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="{}-{}-signups.csv"'.format(
            request.organizer.slug, request.event.slug)
        return response


def _page(request):
    """The list's page to return to, from the form."""
    page = request.POST.get('page', '')
    return page if page.isdigit() else None


class SignupDelete(PluginActiveMixin, EventPermissionRequiredMixin, View):
    """A page that asks, and its POST that deletes one sign-up."""
    permission = 'event.orders:write'

    def signup(self, request, kwargs):
        return get_object_or_404(Preregistration, event=request.event, pk=kwargs['signup'])

    def get(self, request, *args, **kwargs):
        page = request.GET.get('page', '')
        ctx = {'signup': self.signup(request, kwargs), 'page': page if page.isdigit() else ''}
        ctx.update(links(request))
        return render(request, 'pretixplugins/preregistration/signup_delete.html', ctx)

    def post(self, request, *args, **kwargs):
        signup = self.signup(request, kwargs)
        with transaction.atomic():
            # No address in the log: deleting the sign-up removes it.
            request.event.log_action(DELETED, user=request.user, data={'signup': signup.pk})
            # Its link keeps working; its hold ends (signals.release_on_delete).
            signup.delete()
        messages.success(request, gettext('The sign-up has been deleted. Its link, if sent, keeps working.'))
        return redirect(signups_url(request.event, _page(request)))


class SignupSend(PluginActiveMixin, EventPermissionRequiredMixin, View):
    """Its link again: the same voucher, a new email, while the link works
    (resend_problem). The email states the tickets and whole hours left."""
    permission = 'event.orders:write'
    http_method_names = ['post']

    def post(self, request, *args, **kwargs):
        event = request.event
        get_object_or_404(Preregistration, event=event, pk=kwargs['signup'])
        now_dt = now()
        with transaction.atomic():
            # Under the row's lock, against a delete or another send meanwhile.
            signup = Preregistration.objects.select_for_update(of=('self',)).select_related(
                'voucher', 'mail').filter(event=event, pk=kwargs['signup']).first()
            problem = gettext('The sign-up has been deleted.') if signup is None else \
                resend_problem(event, signup, now_dt)
            if problem is None:
                voucher = signup.voucher
                hours = int((voucher.valid_until - now_dt).total_seconds() // 3600)
                is_open = event.presale_start is not None and now_dt >= event.presale_start
                signup.mail = link_mail(event, signup, voucher, is_open, hours,
                                        uses=voucher.max_usages - voucher.redeemed)
                signup.save(update_fields=['mail'])
                event.log_action(RESENT, user=request.user, data={'signup': signup.pk})
        if problem is None:
            messages.success(request, gettext('The link has been sent again.'))
        else:
            messages.error(request, '{} {}'.format(gettext('The link has not been sent again.'), problem))
        return redirect(signups_url(event, _page(request)))


def links(request):
    """Which of the plugin's two pages the user may open, for the links between them."""
    user, organizer, event = request.user, request.organizer, request.event
    return {
        'can_see_settings': user.has_event_permission(organizer, event, 'event.settings.general:write',
                                                      request=request),
        'can_see_signups': user.has_event_permission(organizer, event, 'event.orders:read', request=request),
    }
