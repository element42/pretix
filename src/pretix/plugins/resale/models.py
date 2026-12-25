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
from django.db import models, transaction
from django.db.models import Q
from django.utils.crypto import get_random_string
from django.utils.translation import gettext_lazy as _
from django_scopes import ScopedManager

from pretix.base.models import (
    Event, Item, ItemVariation, OrderPosition, OrderRefund,
)
from pretix.helpers.database import OF_SELF


class ResaleOffer(models.Model):
    """A ticket its holder offers for resale, from the offer to the refund.

    At most one offer per ticket is open (`offered`) at a time; a withdrawn
    offer stays as a record, and the ticket may be offered again."""
    STATE_OFFERED = 'offered'
    STATE_WITHDRAWN = 'withdrawn'
    STATE_SOLD = 'sold'
    STATE_REFUNDING = 'refunding'
    STATE_REFUNDED = 'refunded'
    STATE_REFUND_FAILED = 'refund_failed'
    STATE_CHOICES = (
        (STATE_OFFERED, _('Offered for resale')),
        (STATE_WITHDRAWN, _('Withdrawn')),
        (STATE_SOLD, _('Resold')),
        (STATE_REFUNDING, _('Refund in progress')),
        (STATE_REFUNDED, _('Refunded')),
        (STATE_REFUND_FAILED, _('Refund failed')),
    )

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name='resale_offers')
    position = models.ForeignKey(OrderPosition, on_delete=models.CASCADE, related_name='resale_offers')
    # The resale product the ticket is sold as; PROTECT, as an order
    # position's product is.
    resale_item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name='+')
    # The ticket as it was offered. The refund is made from the price and the
    # resale product from the product, so a ticket that differs from these
    # can no longer be sold on this offer.
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name='+')
    variation = models.ForeignKey(ItemVariation, null=True, on_delete=models.PROTECT, related_name='+')
    price = models.DecimalField(max_digits=13, decimal_places=2)
    state = models.CharField(max_length=20, choices=STATE_CHOICES, default=STATE_OFFERED)
    created = models.DateTimeField(auto_now_add=True)
    # What the seller gets back: the ticket's price minus the resale charge,
    # fixed when the ticket is offered.
    refund_amount = models.DecimalField(max_digits=13, decimal_places=2)
    sold_at = models.DateTimeField(null=True)
    buyer_position = models.ForeignKey(OrderPosition, null=True, on_delete=models.SET_NULL, related_name='+')
    refund_due = models.DateTimeField(null=True)
    refunded_at = models.DateTimeField(null=True)
    # When the offer became `refunding`: a later run reports an offer left
    # `refunding` only once this is older than a margin.
    refund_started = models.DateTimeField(null=True)
    # The seller's refunds made for this offer; their states tell whether it
    # was refunded, and whether a refund failed later.
    refunds = models.ManyToManyField(OrderRefund, related_name='resale_offers')

    objects = ScopedManager(organizer='event__organizer')

    class Meta:
        ordering = ('created', 'pk')
        constraints = [
            models.UniqueConstraint(
                fields=['position'], condition=Q(state='offered'), name='resale_one_open_offer_per_position',
            ),
        ]


def generate_token():
    return get_random_string(40)


class ResaleAlert(models.Model):
    """An address that hears when a ticket of the chosen resale products is
    offered: one per event and address, stopped through its token."""
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name='resale_alerts')
    email = models.EmailField(max_length=254)
    locale = models.CharField(max_length=50)
    token = models.CharField(max_length=40, unique=True, default=generate_token)
    created = models.DateTimeField(auto_now_add=True)
    items = models.ManyToManyField(Item, related_name='+')

    objects = ScopedManager(organizer='event__organizer')

    class Meta:
        ordering = ('created', 'pk')
        constraints = [
            models.UniqueConstraint(fields=['event', 'email'], name='resale_alert_unique_event_email'),
        ]

    @staticmethod
    def normalize_email(email):
        """The form an address is stored and looked up in."""
        return email.strip().lower()

    def save(self, *args, **kwargs):
        self.email = self.normalize_email(self.email)
        super().save(*args, **kwargs)

    @classmethod
    def delete_all(cls, alerts):
        """Deletes the alerts of the queryset under their locks, so that the
        notice of a mail on its way is there to be deleted with its alert."""
        with transaction.atomic():
            # The alerts alone: a lock on their event holds up every order.
            locked = [alert.pk for alert in alerts.select_for_update(of=OF_SELF).order_by('pk')]
            # Asked again: one that was given products meanwhile stays.
            alerts.filter(pk__in=locked).delete()


class ResaleAlertNotice(models.Model):
    """That an alert was emailed about a ticket offered as a resale product,
    and when. Written with the email, so each address is mailed once however
    often the task runs, and one failed email holds up no other."""
    alert = models.ForeignKey(ResaleAlert, on_delete=models.CASCADE, related_name='notices')
    # Without a constraint in the database: checking it would lock the ticket
    # for a moment with each alert mailed, and a hand-over passes over a locked
    # ticket.
    position = models.ForeignKey(OrderPosition, on_delete=models.CASCADE, related_name='+', db_constraint=False)
    resale_item = models.ForeignKey(Item, on_delete=models.CASCADE, related_name='+')
    sent = models.DateTimeField()

    objects = ScopedManager(organizer='alert__event__organizer')

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['alert', 'position', 'resale_item'], name='resale_one_notice_per_alert_and_ticket',
            ),
        ]
