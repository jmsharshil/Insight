from decimal import Decimal
import django.db.models.deletion
from django.db import migrations, models


def populate_remaining_capacity(apps, schema_editor):
    BankAccount = apps.get_model('fees', 'BankAccount')
    for bank in BankAccount.objects.all():
        if bank.max_payment_amount is not None:
            credited = Decimal(str(bank.credited_amount or 0))
            bank.remaining_capacity = max(
                Decimal('0.00'),
                Decimal(str(bank.max_payment_amount)) - credited,
            )
            bank.save(update_fields=['remaining_capacity'])


class Migration(migrations.Migration):

    dependencies = [
        ('fees', '0015_alter_payment_status'),
    ]

    operations = [
        migrations.AlterField(
            model_name='bankaccount',
            name='max_payment_amount',
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                help_text='Total account limit (remains unchanged as cheques are credited).',
                max_digits=12,
                null=True,
            ),
        ),
        migrations.AddField(
            model_name='bankaccount',
            name='credited_amount',
            field=models.DecimalField(
                decimal_places=2,
                default=Decimal('0.00'),
                help_text='Total amount credited into this bank account.',
                max_digits=12,
            ),
        ),
        migrations.AddField(
            model_name='bankaccount',
            name='remaining_capacity',
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                help_text='Remaining account capacity (max_payment_amount - credited_amount).',
                max_digits=12,
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name='payment',
            name='status',
            field=models.CharField(
                choices=[
                    ('approval_pending', 'Approval Pending'),
                    ('received', 'Received'),
                    ('collected', 'Collected'),
                    ('deposited', 'Deposited'),
                    ('credited', 'Credited'),
                    ('bounced', 'Bounced'),
                    ('level_1_approved', 'Level 1 Approved'),
                    ('approved', 'Approved'),
                    ('verified', 'Verified'),
                    ('rejected', 'Rejected'),
                ],
                default='approval_pending',
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name='payment',
            name='payer_bank_name',
            field=models.CharField(blank=True, help_text="Payer's bank name printed on the cheque.", max_length=200),
        ),
        migrations.AddField(
            model_name='payment',
            name='cheque_number',
            field=models.CharField(blank=True, help_text='Cheque number.', max_length=100),
        ),
        migrations.AddField(
            model_name='payment',
            name='name_on_cheque',
            field=models.CharField(blank=True, help_text='Account holder / drawer name on the cheque.', max_length=200),
        ),
        migrations.AddField(
            model_name='payment',
            name='cheque_date',
            field=models.DateField(blank=True, help_text='Date written on the cheque.', null=True),
        ),
        migrations.AddField(
            model_name='payment',
            name='deposited_amount',
            field=models.DecimalField(blank=True, decimal_places=2, help_text='Amount deposited via cheque.', max_digits=10, null=True),
        ),
        migrations.AddField(
            model_name='payment',
            name='deposit_bank_account',
            field=models.ForeignKey(
                blank=True,
                help_text='Institute bank account where the cheque was deposited.',
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='deposited_cheque_payments',
                to='fees.bankaccount',
            ),
        ),
        migrations.AddField(
            model_name='payment',
            name='deposit_date',
            field=models.DateField(blank=True, help_text='Date the cheque was deposited in bank.', null=True),
        ),
        migrations.AddField(
            model_name='payment',
            name='deposit_slip',
            field=models.FileField(blank=True, null=True, upload_to='payments/deposit_slips/'),
        ),
        migrations.AddField(
            model_name='payment',
            name='collected_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='payment',
            name='deposited_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='payment',
            name='credited_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='payment',
            name='bounced_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='payment',
            name='bounce_reason',
            field=models.TextField(blank=True),
        ),
        migrations.RunPython(populate_remaining_capacity, migrations.RunPython.noop),
    ]
