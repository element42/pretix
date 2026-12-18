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
import django.db.models.deletion
from django.db import migrations, models

import pretix.plugins.resale.models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ('pretixbase', '0312_voucher_allow_before_presale_start'),
    ]

    operations = [
        migrations.CreateModel(
            name='ResaleAlert',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False)),
                ('email', models.EmailField(max_length=254)),
                ('locale', models.CharField(max_length=50)),
                ('token', models.CharField(default=pretix.plugins.resale.models.generate_token, max_length=40, unique=True)),
                ('created', models.DateTimeField(auto_now_add=True)),
                ('event', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='resale_alerts', to='pretixbase.event')),
                ('items', models.ManyToManyField(related_name='+', to='pretixbase.item')),
            ],
            options={
                'ordering': ('created', 'pk'),
                'constraints': [models.UniqueConstraint(fields=('event', 'email'), name='resale_alert_unique_event_email')],
            },
        ),
        migrations.CreateModel(
            name='ResaleOffer',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False)),
                ('state', models.CharField(default='offered', max_length=20)),
                ('created', models.DateTimeField(auto_now_add=True)),
                ('refund_amount', models.DecimalField(decimal_places=2, max_digits=13)),
                ('sold_at', models.DateTimeField(null=True)),
                ('refund_due', models.DateTimeField(null=True)),
                ('refunded_at', models.DateTimeField(null=True)),
                ('refund_started', models.DateTimeField(null=True)),
                ('buyer_position', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='pretixbase.orderposition')),
                ('event', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='resale_offers', to='pretixbase.event')),
                ('position', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='resale_offers', to='pretixbase.orderposition')),
                ('resale_item', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='pretixbase.item')),
                ('refunds', models.ManyToManyField(related_name='resale_offers', to='pretixbase.orderrefund')),
            ],
            options={
                'ordering': ('created', 'pk'),
                'constraints': [models.UniqueConstraint(condition=models.Q(('state', 'offered')), fields=('position',), name='resale_one_open_offer_per_position')],
            },
        ),
    ]
