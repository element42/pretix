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
from django.contrib import messages
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django.template.loader import get_template
from django.urls import resolve, reverse
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _, ngettext
from django_scopes import scopes_disabled

from pretix.api.signals import register_webhook_events
from pretix.base.logentrytypes import EventLogEntryType, log_entry_types
from pretix.base.models import Voucher
from pretix.base.signals import event_copy_data, register_data_shredders
from pretix.control.signals import nav_event, nav_event_settings
from pretix.presale.signals import front_page_top

from .forms import (
    CONFIRMED, CONFIRMED_KEY, SESSION_KEY, TOO_MANY, SignupForm,
)
from .models import Preregistration
# The importing of settings also registers the plugin's settings defaults.
from .settings import (
    DELETED, OPENED, RESENT, SENT, TAG, phase, setting, start_over,
)
from .shredder import PreregistrationShredder
from .webhooks import webhook_events


def _url(request, page):
    return reverse('plugins:preregistration:' + page, kwargs={
        'event': request.event.slug,
        'organizer': request.organizer.slug,
    })


@receiver(nav_event_settings, dispatch_uid='preregistration_nav')
def navbar_settings(sender, request, **kwargs):
    if not request.user.has_event_permission(request.organizer, request.event, 'event.settings.general:write',
                                             request=request):
        return []
    url = resolve(request.path_info)
    return [{
        'label': _('Preregistration'),
        'url': _url(request, 'settings'),
        'active': url.namespace == 'plugins:preregistration' and url.url_name == 'settings',
    }]


@receiver(nav_event, dispatch_uid='preregistration_nav_signups')
def navbar_signups(sender, request, **kwargs):
    """The sign-ups in the event's menu, for whoever may view orders."""
    if not request.user.has_event_permission(request.organizer, request.event, 'event.orders:read',
                                             request=request):
        return []
    url = resolve(request.path_info)
    return [{
        'label': _('Preregistration sign-ups'),
        'url': _url(request, 'signups'),
        'icon': 'user-plus',
        'active': url.namespace == 'plugins:preregistration' and url.url_name != 'settings',
    }]


@receiver(front_page_top, dispatch_uid='preregistration_front_page_top')
def front_page_block(sender, request, subevent=None, **kwargs):
    """The sign-up before the link time, the notice from the link time to the
    sale start, nothing otherwise (and nothing for an event series)."""
    if subevent or sender.has_subevents:
        return ''
    # A refused address comes back once, bound, so the field shows it with its
    # error; taken whatever the phase, so it does not stay in the session. A
    # confirmation shows once above the block, on its own event's page only,
    # also above the notice when signing up closed after it (views.confirm).
    refused = request.session.pop(SESSION_KEY, None)
    pending = request.session.get(CONFIRMED_KEY)
    confirmed = isinstance(pending, list) and sender.pk in pending
    if confirmed:
        request.session[CONFIRMED_KEY] = [pk for pk in pending if pk != sender.pk]
    current = phase(sender, now())
    if current == 'signup':
        if refused and refused.get('event') == sender.pk:
            form = SignupForm({'email': refused.get('email', '')})
            if refused.get('too_many'):
                form.add_error('email', TOO_MANY)
        else:
            form = SignupForm()
        return get_template('pretixplugins/preregistration/signup_block.html').render(
            {'event': sender, 'form': form, 'confirmed': CONFIRMED if confirmed else None}, request)
    if current == 'headstart':
        # The field is marked only with pretix's message on the page to point at:
        # a reload keeps ?voucher_invalid, but the message was shown already.
        marked = 'voucher_invalid' in request.GET and any(
            m.level == messages.ERROR for m in messages.get_messages(request))
        return get_template('pretixplugins/preregistration/notice_block.html').render(
            {'event': sender, 'marked': marked, 'confirmed': CONFIRMED if confirmed else None}, request)
    return ''


@receiver(register_webhook_events, dispatch_uid='preregistration_webhooks')
def register_webhooks(sender, **kwargs):
    return webhook_events()


@log_entry_types.new(SENT)
class SentLogEntryType(EventLogEntryType):
    def display(self, logentry, data):
        count = data.get('count', 0)
        return ngettext('Preregistration: {count} link sent.', 'Preregistration: {count} links sent.',
                        count).format(count=count)


@log_entry_types.new(OPENED, _('Preregistration: the public sale opened.'))
@log_entry_types.new(DELETED, _('Preregistration: a sign-up was deleted.'))
@log_entry_types.new(RESENT, _("Preregistration: a sign-up's link was sent again."))
class PreregistrationLogEntryType(EventLogEntryType):
    pass


@receiver(event_copy_data, dispatch_uid='preregistration_copy')
def copy_settings(sender, other, quota_map, **kwargs):
    """pretix has copied the settings: the copy keeps the texts and numbers,
    its quota is the copied quota (none when it was not copied), and it starts
    over (settings.start_over). Sign-ups stay with their event."""
    quota = quota_map.get(setting(other, 'quota'))
    start_over(sender, quota.pk if quota else None)


@receiver(register_data_shredders, dispatch_uid='preregistration_shredder')
def register_shredder(sender, **kwargs):
    return PreregistrationShredder


@receiver(pre_delete, sender=Preregistration, dispatch_uid='preregistration_release_on_delete')
def release_on_delete(sender, instance, **kwargs):
    """A deleted sign-up's link keeps working but holds nothing: the pass knows
    its holds by their sign-up (pass_._holds), so neither the cap nor the
    release at the sale start would find it. An event's deletion has removed
    its vouchers first (Event.delete_sub_objects), so it finds none."""
    with scopes_disabled():
        # From the database, under the row's lock, not the object in hand: it
        # may have been read before its link went out, and a pass sending it
        # now finishes first.
        voucher_id = Preregistration.objects.select_for_update().filter(pk=instance.pk).values_list(
            'voucher_id', flat=True).first()
        if not voucher_id:
            return
        voucher = Voucher.objects.filter(pk=voucher_id, tag=TAG, block_quota=True).first()
        if voucher:
            voucher.block_quota = False
            voucher.save(update_fields=['block_quota'])
            voucher.log_action('pretix.voucher.changed', data={'block_quota': False, 'source': 'preregistration'})
