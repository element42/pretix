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
import copy
import json
import logging
import math
import time

from django import forms
from django.core.exceptions import ValidationError
from django.core.signing import BadSignature, TimestampSigner, b62_encode
from django.utils.timezone import now
from django.utils.translation import gettext, gettext_lazy as _, pgettext_lazy

from pretix.base.models import CartPosition, Order, OrderPosition
from pretix.control.forms import SplitDateTimeField, SplitDateTimePickerWidget

from .channels import IDENTIFIER
from .models import ResaleOffer
from .settings import resale_item_ids, resale_map, turn_on
from .signals import alert_form_fields

MAP_PREFIX = 'tickets_'

logger = logging.getLogger(__name__)


def resale_channel_items(event):
    """The event's products in the resale channel: those limited to some
    sales channels, among them the resale channel."""
    return list(
        event.items.filter(all_sales_channels=False, limit_sales_channels__identifier=IDENTIFIER)
        .distinct().order_by('position', 'pk')
    )


def ticket_choices(event):
    """The admission products a resale product can stand for: those not limited
    to some sales channels that include the resale channel."""
    in_channel = event.items.filter(all_sales_channels=False, limit_sales_channels__identifier=IDENTIFIER)
    return event.items.filter(admission=True).exclude(pk__in=in_channel.values('pk')).order_by('position', 'pk')


def sold_in_resale_channel(event):
    return event.all_sales_channels or event.limit_sales_channels.filter(identifier=IDENTIFIER).exists()


def has_payment_method(event):
    """Whether an active payment method allows the resale channel."""
    for provider in event.get_payment_providers().values():
        # The free provider takes no payment.
        if provider.identifier != 'free' and provider.is_enabled and IDENTIFIER in provider.settings.get(
                '_restrict_to_sales_channels', as_type=list, default=['web']):
            return True
    return False


def in_use(event, product_id):
    """Whether tickets are offered as the resale product, or an unpaid resale
    order or a live cart holds it."""
    return (
        ResaleOffer.objects.filter(resale_item_id=product_id, state=ResaleOffer.STATE_OFFERED).exists() or
        OrderPosition.objects.filter(
            order__event=event, order__status=Order.STATUS_PENDING, order__sales_channel__identifier=IDENTIFIER,
            item_id=product_id,
        ).exists() or
        CartPosition.objects.filter(event=event, item_id=product_id, expires__gte=now()).exists()
    )


class ResaleSettingsForm(forms.Form):
    """The resale settings. The map of ticket types to resale products is one
    field per resale product (`tickets_<id>`); the form saves it as the
    `resale_map` setting. Turning resale on goes through `turn_on`."""
    enabled = forms.BooleanField(
        label=_("Enable resale"),
        help_text=_("Ticket holders can offer their tickets for resale on the resale page of the event."),
        required=False,
    )
    starts = SplitDateTimeField(
        label=_("Resale starts"),
        help_text=_("Empty: when the sale starts, or from now when it has no start."),
        widget=SplitDateTimePickerWidget(),
        required=False,
    )
    ends = SplitDateTimeField(
        label=_("Resale ends"),
        help_text=_("Empty: when the event ends, or when it starts when it has no end."),
        widget=SplitDateTimePickerWidget(),
        required=False,
    )
    charge = forms.DecimalField(
        label=pgettext_lazy("settings label", "Resale charge"),
        help_text=_("What the seller's refund is short of the price: the buyer pays the price, the seller "
                    "gets it back less this charge."),
        min_value=0, max_digits=10, decimal_places=2,
    )
    charge_tax_rule = forms.ModelChoiceField(
        label=_("Tax rule of the charge"),
        help_text=_("Empty: the event's default tax rule."),
        queryset=None,
        required=False,
    )
    grace_days = forms.IntegerField(
        label=_("Days until the refund"),
        help_text=_("The seller is refunded this many days after the sale."),
        min_value=0,
    )

    def __init__(self, *args, obj, **kwargs):
        self.event = obj
        s = obj.settings
        kwargs['initial'] = {
            'enabled': s.resale_enabled,
            'starts': s.resale_starts,
            'ends': s.resale_ends,
            'charge': s.resale_charge,
            'charge_tax_rule': s.resale_charge_tax_rule,
            'grace_days': s.resale_grace_days,
        }
        super().__init__(*args, **kwargs)
        self.fields['charge_tax_rule'].queryset = obj.tax_rules.all()
        self.fields['charge_tax_rule'].empty_label = _("The event's default tax rule")
        self.products = resale_channel_items(obj)
        # Each resale product with the ticket types that now map to it.
        current = resale_map(obj)
        tickets = ticket_choices(obj)
        for product in self.products:
            self.fields[MAP_PREFIX + str(product.pk)] = forms.ModelMultipleChoiceField(
                label=str(product.name),
                queryset=tickets,
                required=False,
                widget=forms.CheckboxSelectMultiple,
                initial=[t for t, r in current.items() if r == product.pk and t != product.pk],
            )

    def map_fields(self):
        """The (resale product, bound field) pairs, for the template."""
        return [(p, self[MAP_PREFIX + str(p.pk)]) for p in self.products]

    def clean_charge_tax_rule(self):
        rule = self.cleaned_data['charge_tax_rule']
        return rule.pk if rule else None

    def _mapping(self):
        """The ticket item ID to resale item ID, from the cleaned data, and
        each ticket's resale products."""
        result, taken = {}, {}
        for product in self.products:
            for ticket in self.cleaned_data.get(MAP_PREFIX + str(product.pk)) or []:
                result[ticket.pk] = product.pk
                taken.setdefault(ticket, []).append(product)
        return result, taken

    def clean(self):
        data = super().clean()
        event = self.event
        errors = []
        mapping, taken = self._mapping()
        chosen = {p for p in self.products if data.get(MAP_PREFIX + str(p.pk))}
        for product in self.products:
            if product not in chosen:
                continue
            if product.limit_sales_channels.exclude(identifier=IDENTIFIER).exists():
                errors.append(ValidationError(
                    gettext("{product} must be sold only in the resale channel.").format(product=product.name),
                    code='channels',
                ))
            quotas = list(event.quotas.filter(items=product).distinct())
            # A quota lists a product's variations apart from the product.
            alone = quotas and all(
                not q.items.exclude(pk=product.pk).exists() and not q.variations.exclude(item=product).exists()
                for q in quotas
            )
            if not alone:
                errors.append(ValidationError(
                    gettext("{product} needs a quota of its own, used by no other product.").format(
                        product=product.name),
                    code='quota',
                ))
        for ticket, products in taken.items():
            if len(products) > 1:
                errors.append(ValidationError(
                    gettext("{ticket} is taken by two resale products.").format(ticket=ticket.name),
                    code='twice',
                ))
        # The products the save would take out of the map, also those that
        # left the resale channel and have no field.
        for product in event.items.filter(pk__in=resale_item_ids(event) - set(mapping.values())):
            if in_use(event, product.pk):
                errors.append(ValidationError(
                    gettext("{product} cannot be taken out of resale now: tickets are offered as it, or a buyer has "
                            "it in an unpaid order or a cart. Keep its ticket types ticked and keep it in the resale "
                            "channel until that is settled.").format(product=product.name),
                    code='in_use',
                ))
        # An empty field is the event's default, not the saved value.
        starts = data.get('starts') or event.presale_start
        ends = data.get('ends') or event.date_to or event.date_from
        if starts and ends and ends <= starts:
            errors.append(ValidationError(_("The resale window must end after it starts."), code='window'))
        if data.get('enabled'):
            if not has_payment_method(event):
                errors.append(ValidationError(
                    _("No active payment method is offered in the resale channel. Allow the resale channel "
                      "in a payment method's settings first."),
                    code='payment',
                ))
            if not sold_in_resale_channel(event):
                errors.append(ValidationError(_("The event is not sold in the resale channel."), code='event_channel'))
        if errors:
            raise ValidationError(errors)
        return data

    def save(self):
        event = self.event
        s = event.settings
        data = self.cleaned_data
        mapping, _taken = self._mapping()
        s.resale_map = json.dumps({str(t): r for t, r in sorted(mapping.items())})
        for name, key in (('starts', 'resale_starts'), ('ends', 'resale_ends'),
                          ('charge_tax_rule', 'resale_charge_tax_rule')):
            if data[name] is None:
                s.delete(key)
            else:
                s.set(key, data[name])
        s.resale_charge = data['charge']
        s.resale_grace_days = data['grace_days']
        if data['enabled']:
            if not s.resale_enabled:
                turn_on(event)
        else:
            s.resale_enabled = False


# The alert form's time stamp: a post sooner than this after the form was
# shown is a robot's; a stamp older than a day is from a page left open or
# from before a deploy, and is asked again.
STAMP_SALT = 'resale-alert'
STAMP_MIN_AGE = 3
STAMP_MAX_AGE = 86400
# A stamp handed out with "This page has expired" is dated this far back, so
# the visitor's next press counts at once.
STAMP_BACKDATE = 10
EXPIRED = _("This page has expired. Please try again.")


def _now():
    return time.time()


class _StampSigner(TimestampSigner):
    """Signs with the form's clock (`_now`), `back` seconds back."""

    def __init__(self, back=0):
        super().__init__(salt=STAMP_SALT)
        self.back = back

    def timestamp(self):
        return b62_encode(int(_now()) - self.back)


def new_stamp(backdated=False):
    """A signed time stamp of now, or of `STAMP_BACKDATE` seconds ago. The
    signed value is the time to the millisecond, so the minimum wait is a
    true `STAMP_MIN_AGE` seconds; TimestampSigner's own stamp is whole
    seconds."""
    back = STAMP_BACKDATE if backdated else 0
    return _StampSigner(back).sign('%.3f' % (_now() - back))


def stamp_age(stamp):
    """Seconds since the stamp was signed, or None for one missing or not
    signed by this form."""
    if not stamp:
        return None
    try:
        value = _StampSigner().unsign(stamp)
        started = float(value)
    except (BadSignature, ValueError):
        return None
    if not math.isfinite(started):
        return None
    return _now() - started


class AlertForm(forms.Form):
    """The resale page's alert form: an address and the resale products it
    wants to hear about, by their IDs, and the fields plugins add through
    `alert_form_fields` after the address. `website` is the honeypot, hidden
    from people, so only a bot fills it in; `started` is the signed time the
    form was first shown."""
    email = forms.EmailField(
        label=_("Email"), max_length=254,
        error_messages={'required': _("Enter your email address.")},
        widget=forms.EmailInput(attrs={'autocomplete': 'email'}),
    )
    items = forms.MultipleChoiceField(
        required=True,
        error_messages={'required': _("Choose at least one ticket."),
                        'invalid_choice': _("This ticket is no longer available.")},
    )
    website = forms.CharField(required=False)
    started = forms.CharField(required=False, widget=forms.HiddenInput)

    OWN = ('email', 'items', 'website', 'started')

    def __init__(self, *args, item_ids=(), event=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['items'].choices = [(str(pk), str(pk)) for pk in item_ids]
        self.extra_names = []
        if event is not None:
            for receiver, response in alert_form_fields.send_robust(event):
                if isinstance(response, Exception):
                    # A broken plugin loses its fields, not the page.
                    logger.error('A receiver of alert_form_fields failed: %r', response, exc_info=response)
                    continue
                if not isinstance(response, dict):
                    continue
                for name, field in response.items():
                    if name not in self.fields:
                        # A copy per form, as Django copies `base_fields`.
                        self.fields[name] = copy.deepcopy(field)
                        self.extra_names.append(name)

    @property
    def extra_fields(self):
        """The plugins' fields, bound, in their order."""
        return [self[name] for name in self.extra_names]

    def extra_data(self):
        """The plugins' fields' cleaned values."""
        return {name: self.cleaned_data.get(name) for name in self.extra_names}

    def stamp_state(self):
        """'young' for a post sooner than `STAMP_MIN_AGE` after the form was
        shown, 'expired' for a stamp missing, bad or older than a day, else
        'ok'."""
        age = stamp_age(self.data.get('started'))
        if age is None or age > STAMP_MAX_AGE:
            return 'expired'
        if age < STAMP_MIN_AGE:
            return 'young'
        return 'ok'
