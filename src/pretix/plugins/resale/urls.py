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
from django.urls import re_path

from .views import (
    AlertStopView, OfferView, ResaleAddView, ResalePageView, SettingsView,
    WithdrawView,
)

urlpatterns = [
    re_path(r'^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/resale/$',
            SettingsView.as_view(), name='settings'),
]

event_patterns = [
    re_path(r'^resale/$', ResalePageView.as_view(), name='page'),
    re_path(r'^resale/add/$', ResaleAddView.as_view(), name='add'),
    re_path(r'^resale/stop/(?P<token>[A-Za-z0-9]+)/$', AlertStopView.as_view(), name='stop'),
    re_path(r'^order/(?P<order>[^/]+)/(?P<secret>[A-Za-z0-9]+)/resale/(?P<position>[0-9]+)/$',
            OfferView.as_view(), name='offer'),
    re_path(r'^order/(?P<order>[^/]+)/(?P<secret>[A-Za-z0-9]+)/resale/(?P<position>[0-9]+)/withdraw/$',
            WithdrawView.as_view(), name='withdraw'),
]
