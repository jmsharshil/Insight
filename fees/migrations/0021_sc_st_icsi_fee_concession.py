from decimal import Decimal
from django.db import migrations


def apply_sc_st_icsi_concession(apps, schema_editor):
    StudentFee = apps.get_model('fees', 'StudentFee')
    for sf in StudentFee.objects.select_related('fee_structure', 'student', 'student__admission').all():
        student = getattr(sf, 'student', None)
        admission = getattr(student, 'admission', None) if student else None
        if not admission:
            continue
        choice = str(getattr(admission, 'icsi_fees_payment', '') or '').strip().lower().replace('-', '_').replace(' ', '_')
        if choice not in ('pay_through_institute', 'through_institute', 'institute'):
            continue
        cat = str(getattr(admission, 'category', '') or '').strip().lower().replace('/', '_').replace('-', '_').replace(' ', '_')
        if cat not in ('sc_st', 'sc', 'st', 'scst'):
            continue
        if Decimal(str(sf.icsi_amount_paid or 0)) > Decimal('0'):
            continue
        fs = getattr(sf, 'fee_structure', None)
        if not fs:
            continue
        reg = Decimal(str(getattr(fs, 'icsi_registration_fees', 0) or 0))
        exam = Decimal(str(getattr(fs, 'icsi_exam_fees', 0) or 0))
        via_cseet = Decimal(str(getattr(fs, 'icsi_registration_fees_via_cseet', 0) or 0))
        direct = Decimal(str(getattr(fs, 'icsi_registration_fees_direct', 0) or 0))
        if via_cseet > 0 and direct > 0:
            qual = str(getattr(admission, 'qualification', '') or '').strip().lower()
            if getattr(admission, 'cseet_percentage', None) is not None or 'cseet' in qual:
                base_total = reg + exam + via_cseet
            elif 'grad' in qual or getattr(admission, 'grad_university', ''):
                base_total = reg + exam + direct
            else:
                base_total = reg + exam + via_cseet
        else:
            base_total = reg + exam + via_cseet + direct
        discounted = (base_total * Decimal('0.50')).quantize(Decimal('0.01'))
        if discounted > Decimal('0') and sf.icsi_total_amount != discounted:
            sf.icsi_total_amount = discounted
            sf.icsi_status = 'pending'
            sf.save(update_fields=['icsi_total_amount', 'icsi_status'])


class Migration(migrations.Migration):

    dependencies = [
        ('fees', '0020_icsi_fee_tracking'),
    ]

    operations = [
        migrations.RunPython(apply_sc_st_icsi_concession, migrations.RunPython.noop),
    ]
