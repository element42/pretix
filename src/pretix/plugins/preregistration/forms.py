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
from django import forms
from django.core.exceptions import ValidationError
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _
from i18nfield.forms import I18nFormField, I18nTextarea, I18nTextInput
from i18nfield.strings import LazyI18nString

from pretix.base.forms import SettingsForm
from pretix.base.forms.validators import PlaceholderValidator
from pretix.base.models import Quota
from pretix.control.forms import SplitDateTimeField, SplitDateTimePickerWidget

from .settings import links_sent

PLACEHOLDERS = _("Placeholders: {event}, {url}, {code}, {tickets} (\"4 tickets\"), {duration} (\"5 hours\"), "
                 "{uses} and {hours} (the numbers alone).")
TEXT_PLACEHOLDERS = ['{event}', '{url}', '{code}', '{tickets}', '{duration}', '{uses}', '{hours}']

# A refused address and its event, for the sign-up block's next render.
SESSION_KEY = 'preregistration_form'
# The events a sign-up was confirmed for: each event's next sign-up block, or
# its notice once signing up has closed, shows the confirmation directly above
# itself, where the visitor signed up.
CONFIRMED_KEY = 'preregistration_confirmed'
TOO_MANY = _("Many people on your network have just signed up. Try again in an hour, or use another network, "
             "for instance mobile data.")
CONFIRMED = _("You are signed up. We will email you a personal link before the public sale.")


def require_link(value):
    """Every language's text holds {url}: pretix leaves a mistyped placeholder as it is, so
    without this check an email could go out without its link."""
    texts = value.data.values() if isinstance(value, LazyI18nString) and isinstance(value.data, dict) else [str(value)]
    for text in texts:
        if text and '{url}' not in text:
            raise ValidationError(_("The text must hold the link: {url}."), code='missing_link')


class SignupForm(forms.Form):
    email = forms.EmailField(
        label=_("Email"),
        max_length=254,
        error_messages={'required': _("Enter your email address.")},
        widget=forms.EmailInput(attrs={'autocomplete': 'email'}),
    )
    # The honeypot: hidden from people, so only a bot fills it in.
    website = forms.CharField(required=False)


class PreregistrationSettingsForm(SettingsForm):
    preregistration_enabled = forms.BooleanField(
        label=_("Enable preregistration"),
        help_text=_("Before the link time, the event page takes sign-ups. At the link time, every sign-up "
                    "gets a personal link that opens the sale before the public sale start."),
        required=False,
    )
    preregistration_links_at = SplitDateTimeField(
        label=_("Link time"),
        help_text=_("The sign-up closes and the links go out. It must lie before the sale start, and it "
                    "can no longer change once links have gone out."),
        widget=SplitDateTimePickerWidget(),
        required=False,
    )
    preregistration_quota = forms.ModelChoiceField(
        label=_("Quota"),
        help_text=_("The links are for this quota's products."),
        queryset=Quota.objects.none(),
        required=False,
    )
    preregistration_uses = forms.IntegerField(
        label=_("Tickets per link"),
        min_value=1,
        max_value=20,
    )
    preregistration_hours = forms.IntegerField(
        label=_("Hours a link is valid"),
        min_value=1,
    )
    preregistration_reserve = forms.IntegerField(
        label=_("Reserved tickets"),
        help_text=_("The oldest sign-ups' links hold their tickets until the public sale start, up to "
                    "this many tickets in all. Later links hold nothing. 0: no link holds tickets. The "
                    "holds end at the first sale start; a sale start moved later does not restore them."),
        min_value=0,
    )
    preregistration_subject = I18nFormField(
        label=_("Email subject"),
        help_text=_("Placeholder: {event}."),
        widget=I18nTextInput,
        validators=[PlaceholderValidator(['{event}'])],
    )
    preregistration_text = I18nFormField(
        label=_("Email text"),
        help_text=PLACEHOLDERS,
        widget=I18nTextarea,
        validators=[PlaceholderValidator(TEXT_PLACEHOLDERS), require_link],
    )
    preregistration_text_reserved = I18nFormField(
        label=_("Email text for a link that holds tickets"),
        help_text=format_lazy('{} {}', _("A text saved earlier keeps its own wording when the default text "
                                         "changes."), PLACEHOLDERS),
        widget=I18nTextarea,
        validators=[PlaceholderValidator(TEXT_PLACEHOLDERS), require_link],
    )
    preregistration_text_open = I18nFormField(
        label=_("Email text for a link sent after the sale start"),
        help_text=format_lazy('{} {}', _("For a sign-up whose link goes out once the public sale is open."),
                              PLACEHOLDERS),
        widget=I18nTextarea,
        validators=[PlaceholderValidator(TEXT_PLACEHOLDERS), require_link],
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['preregistration_quota'].queryset = self.obj.quotas.filter(subevent__isnull=True)
        self.links_sent = links_sent(self.obj)
        if self.links_sent:
            self.fields['preregistration_links_at'].disabled = True

    def clean_preregistration_quota(self):
        quota = self.cleaned_data['preregistration_quota']
        return quota.pk if quota else None

    def clean(self):
        data = super().clean()
        if not data.get('preregistration_enabled'):
            return data
        event = self.obj
        if event.has_subevents:
            raise ValidationError(_("An event with dates (an event series) cannot use preregistration."))
        if not event.presale_start:
            raise ValidationError(_("Preregistration needs the event's sale start: set it in the event's settings."))
        links_at = data.get('preregistration_links_at')
        if not links_at:
            raise ValidationError(_("Preregistration needs a link time."))
        if not data.get('preregistration_quota'):
            raise ValidationError(_("Preregistration needs a quota."))
        # Once links are out, the sale start may still move (the link time is
        # locked), so the order is checked only while the link time can change.
        if not self.links_sent and links_at >= event.presale_start:
            raise ValidationError(_("The link time must lie before the sale start."))
        return data
