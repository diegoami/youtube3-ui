"""Jobs: progress, the log cap, cancelling and running a worker."""

from conftest import wait_until

from youtube3_ui import jobs
from youtube3_ui.jobs import Job, JobRunner

VIDEO = "jNQXAC9IVRw"


def make_job(**changes):
    return Job(id="1", action="download_video", title="Download", params={}, **changes)


def test_progress_lines_move_the_bar_and_stay_out_of_the_log():
    job = make_job(total=2)
    jobs.record_line(job, "[download]  25.0% of   10.00MiB at  1.00MiB/s ETA 00:08")
    assert (job.progress, job.percent, job.log) == (25.0, 0.0, [])
    jobs.record_line(job, f"[download] Destination: /videos/Me at the zoo [{VIDEO}].webm")
    assert (job.step, job.detail) == (1, f"Me at the zoo [{VIDEO}].webm")
    jobs.record_line(job, "[download] 100% of   10.00MiB in 00:10")
    assert job.log == [f"[download] Destination: /videos/Me at the zoo [{VIDEO}].webm",
                       "[download] 100% of   10.00MiB in 00:10"]
    assert (job.progress, job.percent) == (100.0, 50.0)


def test_the_streams_of_one_video_count_once():
    job = make_job(total=2)
    jobs.record_line(job, f"[download] Destination: /videos/00001 - Me at the zoo [{VIDEO}].f395.mp4")
    jobs.record_line(job, f"[download] Destination: /videos/00001 - Me at the zoo [{VIDEO}].f251.webm")
    assert job.step == 1
    other = "dQw4w9WgXcQ"
    jobs.record_line(job, f"[download] Destination: /videos/00002 - Another [{other}].webm")
    assert job.step == 2


def test_log_is_capped():
    job = make_job()
    for index in range(jobs.MAX_LOG_LINES + 10):
        jobs.record_line(job, f"line {index}")
    assert (len(job.log), job.dropped, job.log[0]) == (jobs.MAX_LOG_LINES, 10, "line 10")


def test_a_queued_job_can_be_cancelled(tmp_path):
    runner = JobRunner(worker=False)
    first, second = runner.start("formats", {"video": "a"}), runner.start("formats", {"video": "b"})
    assert runner.cancel(second.id).status == jobs.CANCELLED
    assert runner.get(first.id).status == jobs.QUEUED
    assert [job.id for job in runner.list()] == [second.id, first.id]
    assert runner.cancel("nope") is None


def test_a_worker_that_cannot_start_fails_the_job(tmp_path):
    runner = JobRunner(python=str(tmp_path / "no-such-python"))
    job = runner.start("formats", {"video": VIDEO})
    wait_until(lambda: job.status not in jobs.ACTIVE)
    assert job.status == jobs.FAILED and "Could not start the worker" in job.error


def test_dry_run_job_runs_in_a_worker(tmp_path):
    runner = JobRunner()
    try:
        job = runner.start("download_video", {"video": VIDEO, "output": str(tmp_path), "dry_run": True})
        wait_until(lambda: job.status not in jobs.ACTIVE)
        assert job.status == jobs.DONE
        assert job.result["text"].startswith(f"Dry run: download https://www.youtube.com/watch?v={VIDEO}")
        assert job.log == [job.result["text"]]
        assert list(tmp_path.iterdir()) == []
    finally:
        runner.shutdown()


def test_a_failed_action_reports_its_error(tmp_path):
    runner = JobRunner()
    try:
        job = runner.start("download_video", {"video": "nope", "output": str(tmp_path), "dry_run": True})
        wait_until(lambda: job.status not in jobs.ACTIVE)
        assert job.status == jobs.FAILED
        assert job.error.startswith("Expected an 11-character")
    finally:
        runner.shutdown()
