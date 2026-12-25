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
import json

import django.db.models.deletion
from django.db import migrations, models


def fill(apps, schema_editor):
    """An offer made before this kept the ticket as it was offered in its log
    entry; one without that data, or of a product since deleted, takes the
    ticket as it is."""
    ResaleOffer = apps.get_model('resale', 'ResaleOffer')
    LogEntry = apps.get_model('pretixbase', 'LogEntry')
    if not ResaleOffer.objects.exists():
        return
    items = set(apps.get_model('pretixbase', 'Item').objects.values_list('pk', flat=True))
    variations = set(apps.get_model('pretixbase', 'ItemVariation').objects.values_list('pk', flat=True)) | {None}
    offered = {}
    for entry in LogEntry.objects.filter(action_type='pretix.plugins.resale.offered').order_by('pk').iterator():
        data = json.loads(entry.data)
        if 'price' in data and data.get('item') in items and data.get('variation') in variations:
            offered[data.get('offer')] = data
    for offer in ResaleOffer.objects.select_related('position').iterator():
        data = offered.get(offer.pk)
        offer.item_id = data['item'] if data else offer.position.item_id
        offer.variation_id = data.get('variation') if data else offer.position.variation_id
        offer.price = data['price'] if data else offer.position.price
        offer.save(update_fields=['item', 'variation', 'price'])


class Migration(migrations.Migration):

    dependencies = [
        ('pretixbase', '0312_voucher_allow_before_presale_start'),
        ('resale', '0002_offer_refunds'),
    ]

    operations = [
        migrations.AddField(
            model_name='resaleoffer',
            name='item',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+',
                                    to='pretixbase.item'),
        ),
        migrations.AddField(
            model_name='resaleoffer',
            name='variation',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+',
                                    to='pretixbase.itemvariation'),
        ),
        migrations.AddField(
            model_name='resaleoffer',
            name='price',
            field=models.DecimalField(decimal_places=2, max_digits=13, null=True),
        ),
        migrations.CreateModel(
            name='ResaleAlertNotice',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False)),
                ('sent', models.DateTimeField()),
                ('alert', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='notices',
                                            to='resale.resalealert')),
                ('position', models.ForeignKey(db_constraint=False, on_delete=django.db.models.deletion.CASCADE, related_name='+',
                                               to='pretixbase.orderposition')),
                ('resale_item', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='+',
                                                  to='pretixbase.item')),
            ],
        ),
        migrations.AddConstraint(
            model_name='resalealertnotice',
            constraint=models.UniqueConstraint(fields=('alert', 'position', 'resale_item'),
                                               name='resale_one_notice_per_alert_and_ticket'),
        ),
        migrations.RunPython(fill, migrations.RunPython.noop),
    ]
