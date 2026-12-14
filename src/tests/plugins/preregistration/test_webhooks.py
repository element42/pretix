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
import json

import pytest
import responses
from django.utils import translation
from django_scopes import scopes_disabled

from pretix.api.webhooks import get_all_webhook_events
from pretix.base.models import LogEntry, User
from pretix.plugins.preregistration.settings import OPENED, SENT


def payload(event, action_type, data):
    entry = event.log_action(action_type, data=data)
    return get_all_webhook_events()[action_type].build_payload(entry)


def displayed(event, action_type, data):
    with translation.override('en'):
        return str(event.log_action(action_type, data=data).display())


@pytest.mark.django_db
def test_log_entries_display_in_the_event_log(event):
    assert displayed(event, SENT, {'count': 3}) == 'Preregistration: 3 links sent.'
    assert displayed(event, SENT, {'count': 1}) == 'Preregistration: 1 link sent.'
    assert displayed(event, OPENED, {'presale_start': '2030-01-10T15:00:00+00:00'}) == \
        'Preregistration: the public sale opened.'


@pytest.mark.django_db
def test_sent_webhook_message_in_dutch(event):
    event.settings.locale = 'nl'
    assert payload(event, SENT, {'count': 3})['message'] == 'Voorregistratie: 3 links verstuurd'
    assert payload(event, SENT, {'count': 1})['message'] == 'Voorregistratie: 1 link verstuurd'


@pytest.mark.django_db
def test_opened_webhook_message_in_dutch(event):
    event.settings.locale = 'nl'
    assert payload(event, OPENED, {'presale_start': '2030-01-10T15:00:00+00:00'})['message'] == 'Publieke verkoop open'


@pytest.mark.django_db
def test_webhook_message_in_english_event(event):
    event.settings.locale = 'en'
    with translation.override('nl'):
        # The event's language, not the one active where the webhook is built.
        assert payload(event, SENT, {'count': 3})['message'] == 'Preregistration: 3 links sent'
        assert payload(event, OPENED, {})['message'] == 'Public sale open'


@pytest.mark.django_db
def test_webhook_message_in_german_event(event):
    event.settings.locale = 'de'
    assert payload(event, SENT, {'count': 3})['message'] == 'Vorregistrierung: 3 Links versendet'
    assert payload(event, OPENED, {})['message'] == 'Öffentlicher Verkauf läuft'


@pytest.mark.django_db
def test_webhook_message_with_the_event_region(event):
    event.settings.locale = 'nl'
    event.settings.region = 'BE'
    assert payload(event, OPENED, {})['message'] == 'Publieke verkoop open'


@pytest.mark.django_db
def test_a_deleted_event_gives_no_payload(event):
    # A delivery or retry after the event's deletion (its log entries keep no
    # event) is dropped, as pretix does for its own event webhooks.
    entry = event.log_action(SENT, data={'count': 2})
    LogEntry.objects.filter(pk=entry.pk).update(event=None)
    with scopes_disabled():
        entry = LogEntry.objects.get(pk=entry.pk)
    assert get_all_webhook_events()[SENT].build_payload(entry) is None


@pytest.mark.django_db
def test_webhook_payload_has_pretix_fields(event):
    entry = event.log_action(SENT, data={'count': 2})
    assert get_all_webhook_events()[SENT].build_payload(entry) == {
        'notification_id': entry.pk,
        'organizer': 'dummy',
        'event': 'dummy',
        'action': SENT,
        'count': 2,
        'message': 'Preregistration: 2 links sent',
    }


@pytest.mark.django_db
def test_events_are_offered_in_the_webhook_form(client, organizer):
    user = User.objects.create_user('admin@example.org', 'admin')
    team = organizer.teams.create(all_organizer_permissions=True, name='Admin')
    team.members.add(user)
    client.force_login(user)
    content = client.get('/control/organizer/dummy/webhook/add').content.decode()
    assert 'value="{}"'.format(SENT) in content
    assert 'value="{}"'.format(OPENED) in content


@pytest.mark.django_db
@responses.activate
def test_a_logged_send_posts_the_webhook(event, django_capture_on_commit_callbacks):
    responses.add(responses.POST, 'https://ntfy.example/prereg', status=200)
    event.settings.locale = 'nl'
    webhook = event.organizer.webhooks.create(enabled=True, target_url='https://ntfy.example/prereg', all_events=True)
    webhook.listeners.create(action_type=SENT)
    with django_capture_on_commit_callbacks(execute=True):
        event.log_action(SENT, data={'count': 5})
    assert len(responses.calls) == 1
    body = responses.calls[0].request.body
    assert json.loads(body.decode() if isinstance(body, bytes) else body)['message'] == 'Voorregistratie: 5 links verstuurd'
    with scopes_disabled():
        assert webhook.calls.last().success
