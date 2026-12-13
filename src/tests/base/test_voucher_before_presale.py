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
"""The voucher's flag that allows buying before the sale start, in the model and the forms."""
from datetime import timedelta

import pytest
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import Event, Organizer, Voucher
from pretix.control.forms.vouchers import VoucherBulkForm, VoucherForm


@pytest.fixture
def event():
    o = Organizer.objects.create(name='Dummy', slug='dummy')
    with scopes_disabled():
        yield Event.objects.create(organizer=o, name='Dummy', slug='dummy', date_from=now(),
                                   presale_start=now() + timedelta(days=1))


@pytest.mark.django_db
def test_the_flag_is_off_by_default(event):
    assert not event.vouchers.create().allow_before_presale_start


@pytest.mark.django_db
def test_allows_before_presale_start(event):
    v = event.vouchers.create(allow_before_presale_start=True, max_usages=2)
    assert v.allows_before_presale_start(now())


@pytest.mark.django_db
def test_a_plain_voucher_does_not_allow(event):
    assert not event.vouchers.create(max_usages=2).allows_before_presale_start(now())


@pytest.mark.django_db
def test_an_expired_or_used_voucher_does_not_allow(event):
    expired = event.vouchers.create(allow_before_presale_start=True, valid_until=now() - timedelta(hours=1))
    used = event.vouchers.create(allow_before_presale_start=True, max_usages=1, redeemed=1)
    assert not expired.allows_before_presale_start(now())
    assert not used.allows_before_presale_start(now())


@pytest.mark.django_db
def test_the_refusal_names_a_used_up_or_expired_voucher(event):
    flagged = event.vouchers.create(allow_before_presale_start=True)
    expired = event.vouchers.create(allow_before_presale_start=True, valid_until=now() - timedelta(hours=1))
    used = event.vouchers.create(allow_before_presale_start=True, max_usages=1, redeemed=1)
    plain = event.vouchers.create()
    assert Voucher.presale_start_refusal([flagged, flagged], now()) is None
    assert Voucher.presale_start_refusal([flagged, used], now()) == 'voucher_redeemed'
    assert Voucher.presale_start_refusal([expired], now()) == 'voucher_expired'
    assert Voucher.presale_start_refusal([flagged, plain], now()) == 'not_started'
    assert Voucher.presale_start_refusal([flagged, None], now()) == 'not_started'


def test_control_voucher_form_has_the_checkbox():
    assert 'allow_before_presale_start' in VoucherForm._meta.fields
    assert 'allow_before_presale_start' in VoucherBulkForm._meta.fields
