import argparse

from v6run.cli import _cmd_list
from v6run.images_lock import ImagesLock


def test_cmd_list_reports_no_lock_when_none_is_bundled(monkeypatch, capsys):
    monkeypatch.setattr("v6run.cli.load_images_lock", lambda: None)

    exit_code = _cmd_list(argparse.Namespace())

    assert exit_code == 1
    assert "No images.lock" in capsys.readouterr().err


def test_cmd_list_prints_every_algorithm_sorted_by_name(monkeypatch, capsys):
    lock = ImagesLock(
        repo_tag="v1.0.0",
        commit="abc123",
        images={
            "poisson_regression": {"version": "0.1.1", "digest": "sha256:" + "b" * 64},
            "cox_regression": {"version": "0.1.0", "digest": "sha256:" + "a" * 64},
        },
    )
    monkeypatch.setattr("v6run.cli.load_images_lock", lambda: lock)

    exit_code = _cmd_list(argparse.Namespace())

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "v1.0.0" in out
    cox_line = out.index("cox_regression")
    poisson_line = out.index("poisson_regression")
    assert cox_line < poisson_line  # sorted, not insertion order
    assert "0.1.0" in out and "sha256:" + "a" * 64 in out
