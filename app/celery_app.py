from celery import Celery

from app.config import settings


celery = Celery("worker", broker=settings.redis_url, backend=settings.redis_url)

celery.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_track_started=True,
    result_expires=settings.celery_result_expires,
    task_time_limit=settings.celery_task_time_limit,
    task_soft_time_limit=settings.celery_task_soft_time_limit,
    broker_connection_retry_on_startup=True,
)

celery.autodiscover_tasks(["app.tasks"])
