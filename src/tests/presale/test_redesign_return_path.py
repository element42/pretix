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
# warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU Affero General Public License for more
# details.
#
# You should have received a copy of the GNU Affero General Public License along with this program. If not, see
# <https://www.gnu.org/licenses/>.
#
from django.test import RequestFactory

from pretix.base.templatetags.urlreplace import return_path


def back(url):
    return return_path(RequestFactory().get(url))


def test_drops_what_a_cart_action_adds_and_keeps_the_rest():
    assert back('/o/e/redeem?voucher=A&require_cookie=true&voucher_invalid&cart_id=x&take_cart_id=y&iframe=1') == \
        '/o/e/redeem?voucher=A&iframe=1'


def test_keeps_repeated_keys():
    assert back('/o/e/?a=1&a=2') == '/o/e/?a=1&a=2'


def test_no_query_no_question_mark():
    assert back('/o/e/?require_cookie=true') == '/o/e/'


def test_the_path_stays_escaped():
    assert back('/o/e/%3Fb/?voucher=A%20B') == '/o/e/%3Fb/?voucher=A+B'


def test_a_leading_double_slash_is_no_other_host():
    request = RequestFactory().get('/x')
    request.path = '//evil.example/x'
    assert return_path(request) == '/%2Fevil.example/x'
