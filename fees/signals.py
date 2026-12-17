"""
fees/signals.py — Cross-module signals for Fee payment events.

Post-save hook for Payment model. When verified, calls update_student_fee_status()
to recalculate amounts, mark installments, and sync status (paid/partial/etc).
Receipt generation is handled explicitly in create_student_fee() and PaymentVerifyView.
"""

import logging
from django.db.models.signals import post_save
from django.dispatch import receiver

logger = logging.getLogger(__name__)


@receiver(post_save, sender='fees.Payment')
def payment_status_changed(sender, instance, created, **kwargs):
    """
    Post-save handler for Payment:
      1. If Payment is pending/level_1_approved on a CourseUpgrade fee, mark upgrade
         as 'payment_submitted'.
      2. If Payment is verified/approved, recalculate StudentFee status and
         automatically complete any linked pending CourseUpgrade.
    """
    payment_status = getattr(instance, 'status', None)

    if payment_status in ('approval_pending', 'received', 'collected', 'deposited', 'level_1_approved') and instance.student_fee_id:
        try:
            from students.models import CourseUpgrade
            CourseUpgrade.objects.filter(
                student_fee_id=instance.student_fee_id,
                status='payment_pending',
            ).update(status='payment_submitted')
        except Exception as e:
            logger.error(f"CourseUpgrade payment_submitted update error: {e}")
        return

    if payment_status not in ('verified', 'approved', 'credited'):
        return

    try:
        if instance.student_fee_id:
            from .utils import update_student_fee_status
            updated_fee = update_student_fee_status(instance.student_fee_id)
            logger.info(
                f"Payment {instance.receipt_number or instance.id} verified — "
                f"updated StudentFee {updated_fee.id} to status '{updated_fee.status}'"
            )

            # Complete any pending CourseUpgrade (CSEET → CS Executive / CS Executive → CS Professional) linked to this fee
            from students.models import CourseUpgrade
            from students.utils import StudentService

            upgrade = CourseUpgrade.objects.filter(
                student_fee_id=instance.student_fee_id,
                status__in=('payment_pending', 'payment_submitted'),
            ).first()
            if upgrade and updated_fee and updated_fee.amount_paid > 0:
                StudentService.complete_upgrade(
                    upgrade=upgrade,
                    acting_user=getattr(instance, 'verified_by', None),
                )
    except Exception as e:
        logger.error(f"Fee payment signal error for payment {getattr(instance, 'id', 'N/A')}: {e}")
