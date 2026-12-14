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
from django.db import IntegrityError, transaction
from django_scopes import scope, scopes_disabled
from i18nfield.strings import LazyI18nString

from pretix.plugins.preregistration.models import Preregistration


@pytest.fixture(autouse=True)
def organizer_scope(organizer):
    with scope(organizer=organizer):
        yield


@pytest.mark.django_db
def test_email_is_stored_stripped_and_lower_cased(event):
    p = Preregistration.objects.create(event=event, email='  Visitor@Example.ORG ', locale='nl')
    p.refresh_from_db()
    assert p.email == 'visitor@example.org'


@pytest.mark.django_db
def test_one_signup_per_event_and_address(event):
    Preregistration.objects.create(event=event, email='visitor@example.org', locale='nl')
    with pytest.raises(IntegrityError), transaction.atomic():
        Preregistration.objects.create(event=event, email='VISITOR@example.org', locale='en')


@pytest.mark.django_db
def test_the_same_address_signs_up_for_two_events(event, other_event):
    Preregistration.objects.create(event=event, email='visitor@example.org', locale='nl')
    Preregistration.objects.create(event=other_event, email='visitor@example.org', locale='nl')
    with scopes_disabled():
        assert Preregistration.objects.filter(email='visitor@example.org').count() == 2


@pytest.mark.django_db
def test_defaults(event):
    s = event.settings
    assert (s.preregistration_uses, s.preregistration_hours, s.preregistration_reserve) == (4, 48, 0)
    assert not s.preregistration_enabled
    assert s.preregistration_links_at is None
    assert s.preregistration_quota is None
    assert s.preregistration_opened is None


@pytest.mark.django_db
@pytest.mark.parametrize('key', ['subject', 'text', 'text_reserved'])
@pytest.mark.parametrize('language', ['nl', 'nl-informal', 'de', 'de-informal', 'en'])
def test_default_texts_have_the_placeholders(event, key, language):
    value = event.settings.get('preregistration_' + key, as_type=LazyI18nString).localize(language)
    assert value
    expected = ['{event}'] if key == 'subject' else ['{event}', '{url}', '{code}', '{tickets}', '{duration}']
    for placeholder in expected:
        assert placeholder in value, (key, language, placeholder)


@pytest.mark.django_db
@pytest.mark.parametrize('key', ['subject', 'text', 'text_reserved'])
def test_default_texts_come_formal_and_informal(event, key):
    value = event.settings.get('preregistration_' + key, as_type=LazyI18nString)
    assert set(value.data) == {'nl', 'nl-informal', 'de', 'de-informal', 'en'}
    words = lambda lng: set(value.data[lng].replace(',', ' ').replace('.', ' ').split())  # noqa: E731
    assert not words('nl') & {'je', 'Je', 'jou'} and words('nl') & {'u', 'U', 'uw', 'Uw'}
    assert not words('nl-informal') & {'u', 'U', 'uw', 'Uw'} and words('nl-informal') & {'je', 'Je'}
    assert not words('de') & {'du', 'dich', 'dein', 'Dein', 'deinem'} and words('de') & {'Sie', 'Ihr', 'Ihrem'}
    assert not words('de-informal') & {'Sie', 'Ihr', 'Ihrem'} and words('de-informal') & {'du', 'dich', 'Dein', 'deinem'}


@pytest.mark.django_db
def test_email_normalization_is_shared():
    assert Preregistration.normalize_email('  Visitor@Example.ORG ') == 'visitor@example.org'


@pytest.mark.django_db
def test_plugin_is_listed_for_events(event):
    plugin = event.get_available_plugins()['pretix.plugins.preregistration']
    assert (str(plugin.name), plugin.category, str(plugin.author)) == ('Preregistration', 'FEATURE', 'Nachtschaft')
    assert str(plugin.description) == 'Visitors sign up before the sale and get a personal link before the public sale opens.'


@pytest.mark.django_db
def test_the_database_keeps_one_signup_per_lower_cased_address(event):
    # bulk_create skips save(), so the database itself has to compare lower-cased.
    with pytest.raises(IntegrityError), transaction.atomic():
        Preregistration.objects.bulk_create([
            Preregistration(event=event, email='Visitor@example.org', locale='nl'),
            Preregistration(event=event, email='visitor@example.org', locale='nl'),
        ])
