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
"""The voucher API reads and writes ``allow_before_presale_start``."""
import pytest
from django_scopes import scopes_disabled

from pretix.base.models import Voucher


@pytest.mark.django_db
def test_api_reads_and_writes_allow_before_presale_start(token_client, organizer, event, item):
    url = '/api/v1/organizers/{}/events/{}/vouchers/'.format(organizer.slug, event.slug)
    resp = token_client.post(url, data={'item': item.pk, 'allow_before_presale_start': True}, format='json')
    assert resp.status_code == 201
    assert resp.data['allow_before_presale_start'] is True
    with scopes_disabled():
        assert Voucher.objects.get(pk=resp.data['id']).allow_before_presale_start
    resp = token_client.patch('{}{}/'.format(url, resp.data['id']), data={'allow_before_presale_start': False},
                              format='json')
    assert resp.status_code == 200
    assert resp.data['allow_before_presale_start'] is False
