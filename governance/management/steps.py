"""The steps of the scheduled jobs (``fairy_tasks``, ``hourly_tasks``)"""

import logging


logger = logging.getLogger(__name__)


def run_steps(*steps):
    """Runs all steps, also after one failed (logged, Sentry gets it), and
    raises the first error at the end: the cron job fails visibly"""
    errors = []
    for step in steps:
        try:
            step()
        except Exception as exc:
            logger.exception("%s failed", getattr(step, "__name__", step))
            errors.append(exc)
    if errors:
        raise errors[0]
