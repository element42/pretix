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
"""The resale plugin's event settings, its fixed email texts, and what they
mean: the map of ticket types to resale products and the resale window."""
import json
from datetime import datetime
from decimal import Decimal

from django.utils.timezone import now
from django.utils.translation import gettext_noop
from i18nfield.strings import LazyI18nString

from pretix.base.settings import settings_hierarkey

from .channels import IDENTIFIER, ensure_channel

settings_hierarkey.add_default('resale_enabled', False, bool)
settings_hierarkey.add_default('resale_charge', Decimal('2.00'), Decimal)
settings_hierarkey.add_default('resale_grace_days', 7, int)
# None: the event's presale start, else from now.
settings_hierarkey.add_default('resale_starts', None, datetime)
# None: the event's end, else its start.
settings_hierarkey.add_default('resale_ends', None, datetime)
# A JSON object of ticket item ID to resale item ID.
settings_hierarkey.add_default('resale_map', '{}', str)
# The charge's tax rule; None, or one that does not resolve, is the event's
# default tax rule.
settings_hierarkey.add_default('resale_charge_tax_rule', None, int)


def _text(text):
    # Each call marks its text with gettext_noop, where makemessages and the
    # translation test find it.
    return LazyI18nString.from_gettext(text)


# The plugin's emails, as (subject, text): fixed texts in the shop's
# languages, not settings. Placeholders: {event} and {code} (the order) in
# each; for the seller {ticket}, {refund_amount}, {refund_days}
# (resale_grace_days, in the offered email), {refund_date} and {url} (the
# order page); for an alert {items}, {url} (the resale page) and
# {stop_url}; {amount} for a buyer whose ticket was gone.
MAIL_OFFERED = (
    _text(gettext_noop('Your ticket for {event} is offered for resale')),
    _text(gettext_noop(
        'Hello,\n\n'
        'Your ticket {ticket} of order {code} for {event} is now offered for resale. '
        'It stays valid until someone buys it. Once it is sold, we refund {refund_amount}, '
        '{refund_days} days after the sale.\n\n'
        'You can withdraw the offer on your order page until it is sold:\n\n'
        '{url}\n\n'
        'Best regards'
    )),
)
MAIL_WITHDRAWN = (
    _text(gettext_noop('Your ticket for {event} is no longer offered for resale')),
    _text(gettext_noop(
        'Hello,\n\n'
        'Your ticket {ticket} of order {code} for {event} is no longer offered for resale. '
        'You keep your ticket.\n\n'
        '{url}\n\n'
        'Best regards'
    )),
)
MAIL_SOLD = (
    _text(gettext_noop('Your ticket for {event} has been resold')),
    _text(gettext_noop(
        'Hello,\n\n'
        'Your ticket {ticket} of order {code} for {event} has been resold and is no longer valid. '
        'We refund {refund_amount} on {refund_date}.\n\n'
        '{url}\n\n'
        'Best regards'
    )),
)
MAIL_REFUNDED = (
    _text(gettext_noop('Your refund for the resold ticket for {event}')),
    _text(gettext_noop(
        'Hello,\n\n'
        'We have refunded {refund_amount} for your resold ticket {ticket} of order {code} for {event}.\n\n'
        '{url}\n\n'
        'Best regards'
    )),
)
MAIL_ALERT_SET = (
    _text(gettext_noop('Your resale alert for {event}')),
    _text(gettext_noop(
        'Hello,\n\n'
        'We will email you when a ticket for {event} is offered for resale: {items}. '
        'Whoever buys first gets the ticket.\n\n'
        'The resale page: {url}\n\n'
        'To stop these emails: {stop_url}\n\n'
        'Best regards'
    )),
)
MAIL_ALERT = (
    _text(gettext_noop('A ticket for {event} is offered for resale')),
    _text(gettext_noop(
        'Hello,\n\n'
        'A ticket for {event} is offered for resale: {items}. Whoever buys first gets it:\n\n'
        '{url}\n\n'
        'To stop these emails: {stop_url}\n\n'
        'Best regards'
    )),
)
MAIL_GONE = (
    _text(gettext_noop('Your resale ticket for {event} was no longer available')),
    _text(gettext_noop(
        'Hello,\n\n'
        'Your payment for order {code} for {event} came after the resale ticket was no longer available. '
        'We have cancelled the order and refund your payment of {amount}.\n\n'
        'Best regards'
    )),
)


def resale_map(event):
    """The event's map of ticket item ID to resale item ID, in which each
    resale product maps to itself, as it can be resold too. An entry that is
    not a pair of IDs is left out."""
    try:
        raw = json.loads(event.settings.resale_map or '{}')
    except ValueError:
        return {}
    if not isinstance(raw, dict):
        return {}
    result = {}
    for ticket, resale in raw.items():
        try:
            result[int(ticket)] = int(resale)
        except (TypeError, ValueError):
            continue
    for resale in set(result.values()):
        result[resale] = resale
    return result


def resale_item_ids(event):
    """The IDs of the event's resale products."""
    return set(resale_map(event).values())


def _start(event):
    return event.settings.resale_starts or event.presale_start


def _end(event):
    return event.settings.resale_ends or event.date_to or event.date_from


def window(event):
    """When resale runs, as (start, end): the set times, else from the
    presale start (or from now) to the event's end (or its start)."""
    return _start(event) or now(), _end(event)


def window_open(event, now_dt):
    """Whether `now_dt` lies in the resale window, its end excluded."""
    start = _start(event)
    return (start is None or start <= now_dt) and now_dt < _end(event)


def turn_on(event):
    """Turns resale on for the event: the organiser gets the resale channel,
    and the order placed and paid emails go out in it as in the shop."""
    ensure_channel(event.organizer)
    channels = list(event.settings.mail_sales_channel_placed_paid)
    if IDENTIFIER not in channels:
        event.settings.mail_sales_channel_placed_paid = channels + [IDENTIFIER]
    event.settings.resale_enabled = True
