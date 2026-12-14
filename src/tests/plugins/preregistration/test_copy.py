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
import pytest
from django_scopes import scopes_disabled

from pretix.base.models import Event
from pretix.plugins.preregistration.models import Preregistration

from .conftest import EVENT_DATE
from .test_pass import AT, LINKS_AT, set_up, sign_up


def copy(event):
    with scopes_disabled():
        new = Event.objects.create(organizer=event.organizer, name='Copy', slug='copy', date_from=EVENT_DATE)
        new.copy_data_from(event)
        return Event.objects.get(pk=new.pk)


@pytest.fixture
def ready(event):
    """An event whose links went out and whose sale opened."""
    quota = set_up(event)
    event.settings.preregistration_uses = 2
    event.settings.preregistration_hours = 24
    event.settings.preregistration_reserve = 6
    event.settings.preregistration_subject = 'Your link'
    event.settings.preregistration_opened = AT
    return quota


@pytest.mark.django_db
def test_copy_keeps_settings_and_maps_the_quota(event, ready):
    new = copy(event)
    with scopes_disabled():
        new_quota = new.quotas.get(name='Tickets')
    assert new_quota.pk != ready.pk
    assert new.settings.preregistration_quota == new_quota.pk
    assert new.settings.preregistration_links_at == LINKS_AT
    assert new.settings.preregistration_uses == 2
    assert new.settings.preregistration_hours == 24
    assert new.settings.preregistration_reserve == 6
    assert str(new.settings.preregistration_subject) == 'Your link'
    assert 'pretix.plugins.preregistration' in new.get_plugins()


@pytest.mark.django_db
def test_copy_has_no_signups_and_no_opened(event, ready):
    sign_up(event, 'a@example.org')
    new = copy(event)
    with scopes_disabled():
        assert not Preregistration.objects.filter(event=new).exists()
    assert new.settings.preregistration_opened is None
    assert event.settings.preregistration_opened == AT


@pytest.mark.django_db
def test_copy_has_preregistration_off(event, ready):
    new = copy(event)
    assert new.settings.preregistration_enabled is False
    assert event.settings.preregistration_enabled is True


@pytest.mark.django_db
def test_copy_forgets_a_quota_it_did_not_copy(event, ready):
    event.settings.preregistration_quota = ready.pk + 1000
    new = copy(event)
    assert new.settings.preregistration_quota is None


@pytest.mark.django_db
def test_copy_of_an_event_without_preregistration_stores_nothing(event):
    new = copy(event)
    with scopes_disabled():
        assert not [s.key for s in new.settings._objects.all() if s.key.startswith('preregistration_')]
