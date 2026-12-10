"""Celery tasks. Messages carry a job ID only; the job row has the rest."""

from celery import shared_task

from . import services


@shared_task(name="jobs.run_job", ignore_result=True)
def run_job(job_id: str) -> str:
    outcome = services.execute(job_id)
    if outcome.status == "retry" and outcome.retry_in is not None:
        # If this message is lost, the sweeper dispatches the job once due.
        services.dispatch(job_id, countdown=outcome.retry_in.total_seconds())
    return outcome.status


@shared_task(name="jobs.dispatch_due_jobs", ignore_result=True)
def dispatch_due_jobs() -> int:
    """Re-send due retries and jobs whose worker died; run by Celery beat."""
    sent = 0
    for job_id in services.due_jobs():
        sent += services.dispatch(job_id)
    return sent
