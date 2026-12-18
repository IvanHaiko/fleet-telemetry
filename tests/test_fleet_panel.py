"""Operator requests must remain within the active session and library."""

from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import pytest

from runtime.recording import panel
from runtime.recording import panel_services as services
from runtime.recording.panel_history import list_runs


def test_only_one_operation_and_only_member_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(panel, "DATA", tmp_path)
    console = panel.Console()
    console.sources["chosen"] = "a.ulg"
    console.state["phase"] = "Running"
    with pytest.raises(ValueError, match="not in this session"):
        console.submit("pause", "chosen")
    with pytest.raises(ValueError, match="Select a recording"):
        console.submit("add", "another.ulg")
    console.busy = "complete"
    with pytest.raises(ValueError, match="already running"):
        console.submit("stop", "")


def test_partial_evidence_does_not_hide_other_runs_or_last_sample(
    tmp_path: Path,
) -> None:
    for name, content in (
        ("first", '{"source":"f09","compose_project":"one"}'),
        ("second", '{"source":'),
    ):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "ops.json").write_text(content, encoding="utf-8")
    assert {r["run"]: r["project"] for r in list_runs(tmp_path)} == {
        "first": "one",
        "second": None,
    }
    sample = tmp_path / "observe.jsonl"
    sample.write_bytes(b'{"visible":7}\n{"visible":')
    assert panel.last_sample(sample) == {"visible": 7}


def test_healthy_flink_can_have_zero_jobs_and_s3_probe_can_be_unknown() -> None:
    response = CompletedProcess([], 0, '{"jobs-running":0,"taskmanagers":1}', "")
    with patch.object(services, "docker", return_value=response):
        flink = services.probe("jobmanager", "job-id", "Up", None)
    assert (flink["state"], flink["jobs"]) == ("Live", 0)
    assert services.probe("archive", "archive-id", "Up", None)["state"] == "Unknown"


def test_embedded_session_requires_verified_viewer_role() -> None:
    outputs = [
        "123456789abc",
        "127.0.0.1:13003",
        '{"login":"fleet_panel_viewer","isGrafanaAdmin":false}',
        '[{"role":"Editor"}]',
    ]
    with (
        patch.object(
            services,
            "docker",
            side_effect=[CompletedProcess([], 0, output, "") for output in outputs],
        ) as requests,
        pytest.raises(ValueError, match="Viewer role"),
    ):
        services.viewer_cookie("fleet-panel-local")
    assert all(
        "http://127.0.0.1:3000/login" not in call.args
        for call in requests.call_args_list
    )


def test_cloud_console_reads_session_state_and_refuses_actions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from argparse import Namespace

    from runtime.recording import cloud_panel

    run = "fleet-cloud-test"
    state = tmp_path / run / "state"
    (state / "players").mkdir(parents=True)
    (tmp_path / run / "config").mkdir()
    (tmp_path / run / "config" / "serve.json").write_text(
        '{"sql_reader":{"database":"fleet_cloud_test"}}', encoding="utf-8"
    )
    (state / "gateway-status.json").write_text(
        '{"status":"running","published":40,"written_ms":10000,"vehicles":'
        '{"ulog-a":{"label":"ULog a","published":30,"last_heartbeat_ms":9000},'
        '"ulog-b":{"label":"ULog b","published":10,"last_heartbeat_ms":7500}}}',
        encoding="utf-8",
    )
    (state / "archive-status.json").write_text('{"input_next":38}', encoding="utf-8")
    (state / "players" / "ulog-a.status.json").write_text(
        '{"status":"running","sent":30,"total":90}', encoding="utf-8"
    )
    monkeypatch.setenv("RECORDING_GRAFANA_READER_PASSWORD", "reader")
    console = cloud_panel.CloudConsole(
        Namespace(
            run_id=run,
            region="eu-central-1",
            application="app",
            archive_bucket="bucket",
            evidence=str(tmp_path),
            sql_user="recording_grafana",
        )
    )
    monkeypatch.setattr(
        console,
        "sql_sample",
        lambda: {"visible": 35, "facts": 35, "observed": 2, "age_ms": 800.0},
    )
    console.step(with_health=False)
    s = console.snapshot()
    assert (s["phase"], s["mode"]) == ("Running", "cloud")
    stream, fleet = s["stream"], s["fleet"]
    assert isinstance(stream, dict) and isinstance(fleet, dict)
    assert stream["ack"] == 40 and stream["archived"] == 38
    assert stream["visible"] == 35
    rows = {r["vehicle"]: r for r in fleet["vehicles"]}
    assert rows["ulog-a"]["heartbeat_age_ms"] == 1000
    assert (rows["ulog-a"]["sent"], rows["ulog-b"]["player"]) == (30, None)
    with pytest.raises(ValueError, match="read-only"):
        console.submit("stop", "")
