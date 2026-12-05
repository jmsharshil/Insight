from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('fees', '0014_feestructure_is_combo'),
    ]

    operations = [
        migrations.AlterField(
            model_name='payment',
            name='status',
            field=models.CharField(
                choices=[
                    ('approval_pending', 'Approval Pending'),
                    ('received', 'Received'),
                    ('level_1_approved', 'Level 1 Approved'),
                    ('approved', 'Approved'),
                    ('verified', 'Verified'),
                    ('rejected', 'Rejected'),
                ],
                default='approval_pending',
                max_length=20,
            ),
        ),
    ]
