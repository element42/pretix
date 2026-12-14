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
from django.dispatch import receiver
from django.template.loader import get_template
from django.urls import resolve, reverse
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _

from pretix.control.signals import nav_event_settings
from pretix.presale.signals import front_page_top

from .forms import SESSION_KEY, SignupForm
# The importing of settings also registers the plugin's settings defaults.
from .settings import phase


@receiver(nav_event_settings, dispatch_uid='preregistration_nav')
def navbar_settings(sender, request, **kwargs):
    if not request.user.has_event_permission(request.organizer, request.event, 'event.settings.general:write',
                                             request=request):
        return []
    return [{
        'label': _('Preregistration'),
        'url': reverse('plugins:preregistration:settings', kwargs={
            'event': request.event.slug,
            'organizer': request.organizer.slug,
        }),
        'active': resolve(request.path_info).namespace == 'plugins:preregistration',
    }]


@receiver(front_page_top, dispatch_uid='preregistration_front_page_top')
def front_page_block(sender, request, subevent=None, **kwargs):
    """The sign-up before the link time, the notice from the link time to the
    sale start, nothing otherwise (and nothing for an event series)."""
    if subevent or sender.has_subevents:
        return ''
    # A refused address comes back once, bound, so the field shows it with its
    # error; taken whatever the phase, so it does not stay in the session.
    refused = request.session.pop(SESSION_KEY, None)
    current = phase(sender, now())
    if current == 'signup':
        if refused and refused.get('event') == sender.pk:
            form = SignupForm({'email': refused.get('email', '')})
        else:
            form = SignupForm()
        return get_template('pretixplugins/preregistration/signup_block.html').render(
            {'event': sender, 'form': form}, request)
    if current == 'headstart':
        return get_template('pretixplugins/preregistration/notice_block.html').render(
            {'event': sender}, request)
    return ''
