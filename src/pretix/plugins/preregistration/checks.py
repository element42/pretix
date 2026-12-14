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
"""What keeps the links from buying, for the settings page to warn about
(spec, "The control panel"). It refuses nothing: each can be on purpose, or
fixed elsewhere in the event's settings before the link time."""
from datetime import timedelta

from django.utils.translation import gettext as _, ngettext

from .settings import links_sent, send_from, setting


def problems(event, now_dt):
    """The saved settings' problems, as texts in the active language. None
    once the sale has started (the links have done their work by then), for
    an event series (which preregistration is off for) or without a quota."""
    if not event.presale_start or now_dt >= event.presale_start or event.has_subevents:
        return []
    pk = setting(event, 'quota')
    quota = event.quotas.filter(pk=pk).first() if pk else None
    if quota is None:
        return []
    uses, hours, cap = setting(event, 'uses'), setting(event, 'hours'), setting(event, 'reserve')
    links_at, at = setting(event, 'links_at'), send_from(event)
    found = []
    if not event.live:
        found.append(_('The shop is not live, so the links cannot buy.'))
    items = list(quota.items.order_by('position', 'pk').prefetch_related('limit_sales_channels'))
    for item in items:
        if at and not item.is_available(at):
            found.append(_('"{item}" is not on sale at the link time.').format(item=item.name))
        if not item.all_sales_channels and 'web' not in {c.identifier for c in item.limit_sales_channels.all()}:
            found.append(_('"{item}" is not sold in the online shop.').format(item=item.name))
    most = event.settings.max_items_per_order
    if uses > most:
        found.append(_('A link buys up to {uses} tickets, but an order holds at most {most}.').format(
            uses=uses, most=most))
    for item in items:
        if item.max_per_order is not None and uses > item.max_per_order:
            found.append(_('A link buys up to {uses} tickets, but an order holds at most {most} of "{item}".').format(
                uses=uses, most=item.max_per_order, item=item.name))
    if quota.size is not None and cap > quota.size:
        found.append(ngettext(
            'Up to {cap} link holds tickets, but the quota holds {size}.',
            'Up to {cap} links hold tickets, but the quota holds {size}.', cap,
        ).format(cap=cap, size=quota.size))
    if links_at and links_at <= now_dt and not links_sent(event):
        found.append(_('The link time has passed: sign-up is closed, and the links go out at the next run.'))
    if at and at + timedelta(hours=hours) > event.presale_start:
        found.append(ngettext(
            'The links are valid for {hours} hour, past the sale start, which releases the tickets they hold.',
            'The links are valid for {hours} hours, past the sale start, which releases the tickets they hold.',
            hours,
        ).format(hours=hours))
    return found
