import time

from app.celery_app import celery


@celery.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 3})
def run_test_task(self, message: str = "hello", sleep_seconds: int = 2) -> dict:
    time.sleep(sleep_seconds)
    return {
        "task_id": self.request.id,
        "message": message,
        "sleep_seconds": sleep_seconds,
        "status": "processed",
    }
