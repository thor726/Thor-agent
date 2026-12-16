"""A result the platform refused stays visible after later runs.

The job record keeps ``last_delivery_error`` across silent runs; the next
delivered run clears it.
"""
from cron import jobs

REFUSAL = "Bad Request: can't parse entities: unsupported start tag"


def test_silent_run_keeps_the_last_delivery_error(tmp_path, monkeypatch):
    monkeypatch.setenv("THOR_HOME", str(tmp_path))
    job = jobs.create_job(prompt="p", schedule="every 1h", deliver="telegram:fixture")

    jobs.mark_job_run(job["id"], True, delivery_error=REFUSAL)
    jobs.mark_job_run(job["id"], True, silent=True)
    assert jobs.get_job(job["id"])["last_run_silent"] is True
    assert REFUSAL in jobs.get_job(job["id"])["last_delivery_error"]
    jobs.mark_job_run(job["id"], True, status="delivery_queued")  # handed off, not sent yet
    assert REFUSAL in jobs.get_job(job["id"])["last_delivery_error"]

    jobs.mark_job_run(job["id"], True)  # a later send that arrived clears it
    assert jobs.get_job(job["id"])["last_delivery_error"] is None
    assert jobs.get_job(job["id"])["last_run_silent"] is False
