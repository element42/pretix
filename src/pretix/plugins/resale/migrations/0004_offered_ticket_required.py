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


def _item_null(rule):
    def run(apps, schema_editor):
        # SQLite, for development and tests, keeps the column nullable.
        if schema_editor.connection.vendor == 'postgresql':
            schema_editor.execute('ALTER TABLE resale_resaleoffer ALTER COLUMN item_id %s NOT NULL' % rule)
    return run


class Migration(migrations.Migration):
    # Apart from 0003: PostgreSQL refuses to change a table in the transaction that filled its foreign keys.

    dependencies = [
        ('resale', '0003_offered_ticket'),
    ]

    operations = [
        # Not Django's AlterField on the foreign key: it drops and makes the constraint again, for which PostgreSQL
        # locks the shop's product table against every read until the longest open transaction is done.
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunPython(_item_null('SET'), _item_null('DROP'))],
            state_operations=[
                migrations.AlterField(
                    model_name='resaleoffer',
                    name='item',
                    field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+',
                                            to='pretixbase.item'),
                ),
            ],
        ),
        migrations.AlterField(
            model_name='resaleoffer',
            name='price',
            field=models.DecimalField(decimal_places=2, max_digits=13),
        ),
    ]
