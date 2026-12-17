"""
batches/tasks.py
Scheduled background tasks for batch lifecycle management:
  - Auto-activate auto-created upcoming batches on their start_date
  - Promote dual-batch course-upgrade students once their previous batch completes
"""
import logging
from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger(__name__)


def auto_activate_scheduled_batches(today=None) -> dict:
    """
    1. Activates auto-created batches (e.g. course-upgrade / combo batches created with
       is_active=False) once their start_date has arrived (start_date <= today) and
       their coaching period has not ended (end_date is None or end_date >= today).
    2. Promotes dual-batch upgraded students to their new primary course/batch once
       their previous running batch has ended or been deactivated.
    """
    from batches.models import Batch
    from students.utils import StudentService

    if today is None:
        today = timezone.localdate()

    batches_to_activate = Batch.objects.filter(
        is_active=False,
        is_auto_created=True,
        start_date__lte=today,
    ).filter(Q(end_date__isnull=True) | Q(end_date__gte=today))

    activated_ids = []
    for batch in batches_to_activate:
        batch.is_active = True
        batch.save(update_fields=['is_active', 'updated_at'])
        activated_ids.append(str(batch.id))
        logger.info(
            f"[BatchScheduler] Auto-activated batch {batch.name} ({batch.id}) "
            f"on start_date={batch.start_date}"
        )

    promoted_students = StudentService.sync_completed_upgrade_promotions(today=today)

    return {
        'activated_batches_count': len(activated_ids),
        'activated_batch_ids': activated_ids,
        'promoted_students_count': promoted_students,
    }
