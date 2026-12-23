"""CLI integration tests for mode dispatch, exit codes, and PII-free output."""

from __future__ import annotations

import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from producer.cli import main
from producer.stream import ENV_BROKER
from producer.tests.fakes import FakeProducer


def _no_sleep(_seconds: float) -> None:
    pass


def test_stdout_mode_explicit(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main(["--mode", "stdout", "--count", "2", "--seed", "1"], environ={})

    assert code == 0
    records = json.loads(capsys.readouterr().out)
    assert len(records) == 2
    assert all("_chaos_mode" not in record for record in records)


def test_backfill_mode_writes_parquet_and_summary(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "backfill.parquet"

    code = main(
        ["--mode", "backfill", "--output", str(output), "--count", "3", "--seed", "7"],
        environ={},
    )

    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary == {
        "emitted": 3,
        "generated": 3,
        "mode": "backfill",
        "output": str(output),
        "source_id": "producer_backfill",
    }
    assert pq.read_table(output).num_rows == 3


def test_stream_mode_uses_fake_producer_and_sleep(
    capsys: pytest.CaptureFixture[str],
    fake_producer_factory: type[FakeProducer],
) -> None:
    producer = fake_producer_factory()
    sleeps: list[float] = []

    code = main(
        ["--mode", "stream", "--count", "3", "--rate", "2", "--seed", "1"],
        environ={},
        producer_factory=lambda _broker: producer,
        sleep=sleeps.append,
    )

    assert code == 0
    assert len(producer.calls) == 3
    assert sleeps == [0.5, 0.5]
    summary = json.loads(capsys.readouterr().out)
    assert summary == {
        "broker": "127.0.0.1:19092",
        "emitted": 3,
        "generated": 3,
        "mode": "stream",
        "rate": 2.0,
        "source_id": "producer_stream",
        "topic": "property_transactions",
    }


def test_stream_mode_uses_broker_from_environ(
    capsys: pytest.CaptureFixture[str],
    fake_producer_factory: type[FakeProducer],
) -> None:
    producer = fake_producer_factory()
    brokers: list[str] = []

    def factory(broker: str) -> FakeProducer:
        brokers.append(broker)
        return producer

    code = main(
        ["--mode", "stream", "--count", "1"],
        environ={ENV_BROKER: "localhost:19092"},
        producer_factory=factory,
        sleep=_no_sleep,
    )

    assert code == 0
    assert brokers == ["localhost:19092"]
    assert json.loads(capsys.readouterr().out)["broker"] == "localhost:19092"


@pytest.mark.parametrize("mode", ["duplicate", "late-arriving", "bad-schema"])
def test_stream_mode_chaos_all_modes(
    mode: str,
    capsys: pytest.CaptureFixture[str],
    fake_producer_factory: type[FakeProducer],
) -> None:
    producer = fake_producer_factory()

    code = main(
        ["--mode", "stream", "--count", "2", "--seed", "1", "--chaos", mode],
        environ={},
        producer_factory=lambda _broker: producer,
        sleep=_no_sleep,
    )

    assert code == 0
    records = [json.loads(value) for _, _, value in producer.calls]
    expected_count = 3 if mode == "duplicate" else 2
    assert len(records) == expected_count
    chaos_records = [record for record in records if record["_data_origin"] == "chaos"]
    assert len(chaos_records) == 1
    assert chaos_records[0]["_source_id"] == "chaos_injector"
    assert chaos_records[0]["_chaos_mode"] == mode
    assert json.loads(capsys.readouterr().out)["emitted"] == expected_count


def test_backfill_mode_chaos_duplicate(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "duplicate.parquet"

    code = main(
        [
            "--mode",
            "backfill",
            "--output",
            str(output),
            "--count",
            "2",
            "--chaos",
            "duplicate",
        ],
        environ={},
    )

    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["generated"] == 2
    assert summary["emitted"] == 3
    assert summary["chaos"] == "duplicate"
    assert pq.read_table(output).num_rows == 3


def test_backfill_bad_schema_uniform_count_one_succeeds(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "bad-schema.parquet"

    code = main(
        [
            "--mode",
            "backfill",
            "--output",
            str(output),
            "--count",
            "1",
            "--chaos",
            "bad-schema",
        ],
        environ={},
    )

    assert code == 0
    capsys.readouterr()
    table = pq.read_table(output)
    assert pa.types.is_string(table.schema.field("sale_price_cad").type)
    assert table.to_pylist()[0]["_chaos_mode"] == "bad-schema"


def test_backfill_bad_schema_mixed_count_fails_exit_2(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "bad-schema.parquet"

    code = main(
        [
            "--mode",
            "backfill",
            "--output",
            str(output),
            "--count",
            "5",
            "--chaos",
            "bad-schema",
        ],
        environ={},
    )

    assert code == 2
    captured = capsys.readouterr()
    assert "uniform column type" in captured.err
    assert "Traceback" not in captured.err
    assert not output.exists()
    assert list(tmp_path.glob(".*.tmp")) == []


def test_usage_errors_exit_2(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = str(tmp_path / "backfill.parquet")
    json_out = str(tmp_path / "records.json")
    cases = [
        ["--mode", "backfill"],
        ["--mode", "stdout", "--output", output],
        ["--mode", "backfill", "--output", output, "--out", json_out],
        ["--mode", "stdout", "--broker", "127.0.0.1:19092"],
        ["--mode", "stdout", "--topic", "property_transactions"],
        ["--mode", "stdout", "--rate", "5"],
        ["--count", "0"],
        ["--count", "1001"],
        ["--mode", "stdout", "--chaos-index", "0"],
        ["--mode", "stdout", "--chaos", "duplicate"],
        [
            "--mode",
            "backfill",
            "--output",
            output,
            "--count",
            "2",
            "--chaos",
            "duplicate",
            "--chaos-index",
            "-1",
        ],
        [
            "--mode",
            "backfill",
            "--output",
            output,
            "--count",
            "2",
            "--chaos",
            "duplicate",
            "--chaos-index",
            "2",
        ],
        ["--mode", "stream", "--broker", "0.0.0.0:19092"],
        ["--mode", "stream", "--broker", "192.168.1.10:19092"],
        ["--mode", "stream", "--broker", "[::1:19092"],
        ["--mode", "stream", "--broker", "127.0.0.1:19092?"],
        ["--mode", "stream", "--topic", "bad topic"],
        ["--mode", "stream", "--rate", "0"],
        ["--mode", "stream", "--output", output],
    ]

    for argv in cases:
        code = main(argv, environ={})
        captured = capsys.readouterr()
        assert code == 2, (argv, captured.err)
        assert "Traceback" not in captured.err


def test_io_error_exits_1_without_traceback(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "missing" / "backfill.parquet"

    code = main(
        ["--mode", "backfill", "--output", str(output), "--count", "1"],
        environ={},
    )

    assert code == 1
    captured = capsys.readouterr()
    assert "cannot write backfill output" in captured.err
    assert "Traceback" not in captured.err
    assert not output.exists()


def test_delivery_error_exits_1_without_traceback(
    capsys: pytest.CaptureFixture[str],
    fake_producer_factory: type[FakeProducer],
) -> None:
    producer = fake_producer_factory(delivery_error=RuntimeError("boom"))

    code = main(
        ["--mode", "stream", "--count", "1"],
        environ={},
        producer_factory=lambda _broker: producer,
        sleep=_no_sleep,
    )

    assert code == 1
    captured = capsys.readouterr()
    assert "failed delivery" in captured.err
    assert "Traceback" not in captured.err


def test_summaries_and_errors_are_pii_free(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    fake_producer_factory: type[FakeProducer],
) -> None:
    output = tmp_path / "backfill.parquet"
    producer = fake_producer_factory()

    backfill_code = main(
        ["--mode", "backfill", "--output", str(output), "--count", "2"],
        environ={},
    )
    backfill_captured = capsys.readouterr()
    stream_code = main(
        ["--mode", "stream", "--count", "2"],
        environ={},
        producer_factory=lambda _broker: producer,
        sleep=_no_sleep,
    )
    stream_captured = capsys.readouterr()
    error_code = main(
        [
            "--mode",
            "backfill",
            "--output",
            str(tmp_path / "mixed.parquet"),
            "--count",
            "5",
            "--chaos",
            "bad-schema",
        ],
        environ={},
    )
    error_captured = capsys.readouterr()

    assert backfill_code == 0
    assert stream_code == 0
    assert error_code == 2
    combined = (
        backfill_captured.out
        + backfill_captured.err
        + stream_captured.out
        + stream_captured.err
        + error_captured.out
        + error_captured.err
    )
    for forbidden in ("Alex", "@example.invalid", "owner-"):
        assert forbidden not in combined
