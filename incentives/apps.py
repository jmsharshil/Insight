import logging
from django.apps import AppConfig

logger = logging.getLogger(__name__)


class IncentivesConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'incentives'
    verbose_name = 'Incentives'

    def ready(self):
        try:
            from scheduler.services import TaskScheduler
            from incentives.services import release_due_incentives_task
            TaskScheduler.register('release_due_incentives', release_due_incentives_task)
        except Exception as exc:
            logger.debug("Skipping incentive scheduler task registration: %s", exc)
