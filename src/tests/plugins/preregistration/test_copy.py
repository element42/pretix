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

from pretix.base.models import Event, Organizer, Team, User
from pretix.plugins.preregistration.models import Preregistration
from pretix.plugins.preregistration.settings import links_sent, phase

from .conftest import EVENT_DATE
from .test_pass import AT, set_up, sign_up

PLUGIN = 'pretix.plugins.preregistration'


def copy(event, organizer=None, slug='copy'):
    with scopes_disabled():
        new = Event.objects.create(organizer=organizer or event.organizer, name='Copy', slug=slug,
                                   date_from=EVENT_DATE)
        new.copy_data_from(event)
        return Event.objects.get(pk=new.pk)


def preregistration_settings(event):
    with scopes_disabled():
        return {s.key for s in event.settings._objects.all() if s.key.startswith('preregistration_')}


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


def assert_started_over(new):
    assert new.settings.preregistration_enabled is False
    assert new.settings.preregistration_links_at is None
    assert new.settings.preregistration_opened is None
    assert phase(new, AT) == 'off'


@pytest.mark.django_db
def test_copy_keeps_settings_and_maps_the_quota(event, ready):
    new = copy(event)
    with scopes_disabled():
        new_quota = new.quotas.get(name='Tickets')
    assert new_quota.pk != ready.pk
    assert new.settings.preregistration_quota == new_quota.pk
    assert new.settings.preregistration_uses == 2
    assert new.settings.preregistration_hours == 24
    assert new.settings.preregistration_reserve == 6
    assert str(new.settings.preregistration_subject) == 'Your link'
    assert PLUGIN in new.get_plugins()


@pytest.mark.django_db
def test_copy_has_no_signups_and_no_opened(event, ready):
    sign_up(event, 'a@example.org')
    new = copy(event)
    with scopes_disabled():
        assert not Preregistration.objects.filter(event=new).exists()
    assert not links_sent(new)   # so its link time can be set
    assert new.settings.preregistration_opened is None
    assert event.settings.preregistration_opened == AT


@pytest.mark.django_db
def test_copy_has_preregistration_off_and_no_link_time(event, ready):
    new = copy(event)
    assert_started_over(new)
    assert event.settings.preregistration_enabled is True


@pytest.mark.django_db
def test_copy_to_another_organizer(event, ready):
    other = Organizer.objects.create(name='Other', slug='other')
    new = copy(event, organizer=other)
    with scopes_disabled():
        assert new.settings.preregistration_quota == new.quotas.get(name='Tickets').pk
    assert_started_over(new)


@pytest.mark.django_db
def test_the_copys_settings_page_opens(event, ready, client):
    new = copy(event)
    user = User.objects.create_user('admin@example.org', 'admin')
    team = Team.objects.create(organizer=event.organizer, all_event_permissions=True)
    team.members.add(user)
    team.limit_events.add(new)
    client.force_login(user)
    response = client.get('/control/event/dummy/copy/preregistration/')
    assert response.status_code == 200
    assert 'name="preregistration_links_at' in response.content.decode()


@pytest.mark.django_db
def test_copy_forgets_a_quota_it_did_not_copy(event, other_event, ready):
    # A quota of another event: not among the copied ones.
    with scopes_disabled():
        foreign = other_event.quotas.create(name='Tickets', size=5)
    event.settings.preregistration_quota = foreign.pk
    new = copy(event)
    assert new.settings.preregistration_quota is None


@pytest.mark.django_db
def test_copy_of_an_event_without_preregistration_stores_nothing(event):
    new = copy(event)
    assert preregistration_settings(new) == set()


@pytest.mark.django_db
def test_copy_from_an_event_with_the_plugin_off_starts_over_when_enabled(event, ready):
    # The copy receiver runs only with the plugin on; pretix copies the
    # settings anyway, so enabling the plugin on the copy starts it over.
    event.plugins = ''
    event.save()
    new = copy(event)
    assert new.settings.preregistration_quota == ready.pk   # the other event's
    with scopes_disabled():
        new.enable_plugin(PLUGIN)
        new.save()
    assert_started_over(new)
    assert new.settings.preregistration_quota is None
    assert new.settings.preregistration_uses == 2


@pytest.mark.django_db
def test_enabling_the_plugin_again_keeps_the_events_own_settings(event, ready):
    event.plugins = ''
    event.save()
    with scopes_disabled():
        event.enable_plugin(PLUGIN)
        event.save()
    assert event.settings.preregistration_enabled is True
    assert event.settings.preregistration_quota == ready.pk
    assert event.settings.preregistration_opened == AT
