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
from django import template
from django.utils.encoding import escape_uri_path
from django.utils.http import escape_leading_slashes

register = template.Library()


@register.simple_tag
def url_replace(request, *pairs):
    dict_ = request.GET.copy()
    key = None
    for p in pairs:
        if key is None:
            key = p
        else:
            if p == "":
                if key in dict_:
                    del dict_[key]
            else:
                dict_[key] = str(p)
            key = None
    return dict_.urlencode(safe='[]')


# What a cart action's return address leaves out of the page's query: the cart
# view adds require_cookie each time, a refused voucher leaves voucher_invalid,
# and a frame's cart parameters are for its first load.
RETURN_DROPPED = ('require_cookie', 'voucher_invalid', 'cart_id', 'take_cart_id')


@register.simple_tag
def return_path(request):
    """The page's path and query, to come back to after a cart action, without RETURN_DROPPED."""
    query = request.GET.copy()
    for key in RETURN_DROPPED:
        query.pop(key, None)
    encoded = query.urlencode()
    # Escaped as get_full_path escapes it: an encoded ? or # in the path stays one.
    return escape_leading_slashes(escape_uri_path(request.path) + ('?' + encoded if encoded else ''))
