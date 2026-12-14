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
"""What to check before the link time, for the settings page to warn about
(spec, "The control panel"): what keeps the links from going out or from
buying, and holds that end before the links do. It refuses nothing: each can
be on purpose, or fixed elsewhere in the event's settings first. The rules
follow pretix's cart (pretix.base.services.cart) for a top-level position
bought with a voucher in the online shop."""
from datetime import timedelta

from django.conf import settings
from django.utils.translation import gettext as _, ngettext

from .settings import links_sent, send_from, setting

WEB = 'web'


def _in_web_shop(product):
    """An item or variation, with its sales channels prefetched."""
    return product.all_sales_channels or WEB in {c.identifier for c in product.limit_sales_channels.all()}


def _quota(event):
    pk = setting(event, 'quota')
    return event.quotas.filter(pk=pk).first() if pk else None


def problems(event, now_dt, quota=False, sent=None):
    """The saved settings' problems, as texts in the active language. None
    once the sale has started (the links have done their work by then), for
    an event series (which preregistration is off for) or without a quota.
    `quota` and `sent` (whether the links went out) save the queries when the
    caller has them; the quota may be None."""
    if not event.presale_start or now_dt >= event.presale_start or event.has_subevents:
        return []
    if quota is False:
        quota = _quota(event)
    if quota is None:
        return []
    enabled = setting(event, 'enabled')
    uses, hours, cap = setting(event, 'uses'), setting(event, 'hours'), setting(event, 'reserve')
    links_at, at = setting(event, 'links_at'), send_from(event)
    found = []
    if not event.live:
        found.append(_('The shop is not live, so the links are not sent.'))
    if enabled and links_at and links_at <= now_dt and not (links_sent(event) if sent is None else sent):
        found.append(_('The link time has passed, so sign-up is closed.'))
    # The links go out at the link time, or now once it has passed; they buy
    # until their hours end or the sale starts, whichever comes first.
    start = max(at, now_dt) if at else None
    end = min(at + timedelta(hours=hours), event.presale_start) if at else None
    items = list(quota.items.order_by('position', 'pk').select_related('category')
                 .prefetch_related('limit_sales_channels'))
    variations = list(quota.variations.prefetch_related('limit_sales_channels'))
    for item in items:
        name = item.name
        if start and not item.is_available(start):
            found.append(_('"{item}" is not on sale when the links go out.').format(item=name))
        elif start and item.available_until and item.available_until < end:
            found.append(_('"{item}" goes off sale while the links are valid.').format(item=name))
        if not _in_web_shop(item):
            found.append(_('"{item}" is not sold in the online shop.').format(item=name))
        if item.has_variations and not any(
                v.item_id == item.pk and (not start or v.is_available(start)) and _in_web_shop(v)
                for v in variations):
            found.append(_('"{item}" has no variation in the quota that is on sale in the online shop when '
                           'the links go out.').format(item=name))
        if (item.category and item.category.is_addon) or item.require_bundling:
            found.append(_('"{item}" is sold only as an add-on or in a bundle, so the links cannot buy it.').format(
                item=name))
        if item.min_per_order and item.min_per_order > uses:
            found.append(_('An order holds at least {least} of "{item}", more than the {uses} a link buys.').format(
                least=item.min_per_order, item=name, uses=uses))
    most = min(event.settings.max_items_per_order, settings.PRETIX_MAX_ORDER_SIZE)
    if uses > most:
        found.append(_('A link buys up to {uses} tickets, but an order holds at most {most}.').format(
            uses=uses, most=most))
    for item in items:
        # 0 is no limit, as in pretix's cart.
        if item.max_per_order and uses > item.max_per_order:
            found.append(_('A link buys up to {uses} tickets, but an order holds at most {most} of "{item}".').format(
                uses=uses, most=item.max_per_order, item=item.name))
    if quota.size is not None and cap > quota.size:
        found.append(ngettext(
            'The links hold up to {cap} ticket in all, but the quota holds {size}.',
            'The links hold up to {cap} tickets in all, but the quota holds {size}.', cap,
        ).format(cap=cap, size=quota.size))
    if 0 < cap < uses:
        found.append(ngettext(
            'The links hold up to {cap} ticket in all, fewer than one link buys, so no link holds any.',
            'The links hold up to {cap} tickets in all, fewer than one link buys, so no link holds any.', cap,
        ).format(cap=cap))
    # Only when a link can hold: the holds end at the sale start, not with the
    # links, which go on buying from what is left.
    if at and cap >= uses and at + timedelta(hours=hours) > event.presale_start:
        found.append(ngettext(
            'The links are valid for {hours} hour, past the sale start, which releases the tickets they hold.',
            'The links are valid for {hours} hours, past the sale start, which releases the tickets they hold.',
            hours,
        ).format(hours=hours))
    return found
