"""Idle workers poll less often; a claimed job resets the wait."""

from click.testing import CliRunner

from panther_journal import worker_backoff


def test_idle_wait_doubles_and_stays_under_the_heartbeat_window():
    assert [worker_backoff.idle_wait(n) for n in (0, 1, 2, 3, 4, 5, 9)] == [0, 60, 120, 240, 480, 600, 600]
    assert worker_backoff.LONGEST_WAIT < 1200  # pipeline watcher reports a worker offline after 20 minutes


def test_one_shot_ticks_skip_until_the_next_poll_is_due(tmp_path):
    assert worker_backoff.due(tmp_path, now=0)
    assert worker_backoff.record(tmp_path, claimed=False, now=1000) == 60
    assert not worker_backoff.due(tmp_path, now=1030)
    assert worker_backoff.due(tmp_path, now=1060)
    assert worker_backoff.record(tmp_path, claimed=False, now=1060) == 120
    assert worker_backoff.record(tmp_path, claimed=True, now=1200) == 0
    assert worker_backoff.due(tmp_path, now=1200)


def test_unreadable_state_never_blocks_a_poll(tmp_path):
    (tmp_path / worker_backoff.STATE_FILE).write_text("not json")
    assert worker_backoff.due(tmp_path, now=0)


def test_playback_one_shot_worker_backs_off_between_timer_ticks(tmp_path, monkeypatch):
    from panther_journal import cloud, playback_worker

    calls = []

    def api(_config, _method, route, **_kwargs):
        calls.append(route)
        return {}

    monkeypatch.setattr(playback_worker.audio, "executable", lambda name: name)
    monkeypatch.setattr(cloud, "configuration", lambda: {})
    monkeypatch.setattr(cloud, "token", lambda _c: "t")
    monkeypatch.setattr(cloud, "api", api)
    work = tmp_path / "w"
    for _ in range(2):
        result = CliRunner().invoke(playback_worker.worker, ["--work-dir", str(work), "--once"])
        assert result.exit_code == 0, result.output
    # The second tick came before the 60-second idle wait elapsed, so it did not poll.
    assert calls.count("/recording-playback-jobs/claim") == 1


def test_editorial_worker_waits_longer_while_idle(tmp_path, monkeypatch):
    from panther_journal import cloud, editorial

    waits = []

    class Stop(Exception):
        pass

    def sleep(seconds, **_kwargs):
        waits.append(seconds)
        if len(waits) == 4:
            raise Stop()

    monkeypatch.setattr(editorial, "_require_inference", lambda: None)
    monkeypatch.setattr(cloud, "configuration", lambda: {})
    monkeypatch.setattr(cloud, "token", lambda _c: "t")
    monkeypatch.setattr(cloud, "api", lambda _c, _m, route, **_k: {"task": None} if route.endswith("/claim") else {})
    monkeypatch.setattr(worker_backoff, "sleep", sleep)
    result = CliRunner().invoke(editorial.editorial, ["worker", "--work-dir", str(tmp_path / "w")])
    assert isinstance(result.exception, Stop)
    assert waits == [60, 120, 240, 480]
