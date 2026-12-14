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
from datetime import datetime, timezone

import pytest

from pretix.base.models import Event, Organizer, Team, User

SALE_START = datetime(2030, 1, 10, 15, 0, tzinfo=timezone.utc)
# The event itself, after its sale start.
EVENT_DATE = datetime(2030, 2, 1, 20, 0, tzinfo=timezone.utc)


@pytest.fixture
def organizer():
    return Organizer.objects.create(name='Dummy', slug='dummy')


@pytest.fixture
def event(organizer):
    return Event.objects.create(
        organizer=organizer, name='Dummy', slug='dummy', date_from=EVENT_DATE, live=True,
        presale_start=SALE_START, plugins='pretix.plugins.preregistration',
    )


@pytest.fixture
def other_event(organizer):
    return Event.objects.create(
        organizer=organizer, name='Other', slug='other', date_from=EVENT_DATE, live=True,
        plugins='pretix.plugins.preregistration',
    )


@pytest.fixture
def logged_in_client(client, event):
    user = User.objects.create_user('admin@example.org', 'admin')
    team = Team.objects.create(organizer=event.organizer, all_event_permissions=True)
    team.members.add(user)
    team.limit_events.add(event)
    client.force_login(user)
    return client
