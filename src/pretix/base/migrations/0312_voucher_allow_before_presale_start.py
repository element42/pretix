from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("pretixbase", "0311_fix_unshredded_invoices"),
    ]

    operations = [
        migrations.AddField(
            model_name="voucher",
            name="allow_before_presale_start",
            field=models.BooleanField(default=False),
        ),
    ]
