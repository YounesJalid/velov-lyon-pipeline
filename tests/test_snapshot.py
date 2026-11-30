import ast
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import duckdb
import pytest

from velov_pipeline.snapshot import make_snapshot
from velov_pipeline.storage import DuckDBStore

NOTEBOOK = Path(__file__).resolve().parents[1] / "notebooks" / "01_exploration.ipynb"
T0 = datetime(2026, 11, 30, 8, 0)


@pytest.fixture
def source(tmp_path):
    # Dossier avec une apostrophe : le chemin doit être échappé dans le SQL.
    path = tmp_path / "prod d'essai" / "velov.duckdb"
    with DuckDBStore(path) as s:
        s.conn.execute(
            "INSERT INTO stations VALUES ('A', 'Station A', NULL, 45.7, 4.8, 10, ?, ?)", [T0, T0]
        )
    return path


def test_snapshot_copies_tables_and_views(source, tmp_path):
    dest = tmp_path / "analysis" / "analysis.duckdb"
    counts = make_snapshot(source, dest)

    assert counts["stations"] == 1
    with duckdb.connect(str(dest), read_only=True) as conn:
        views = {r[0] for r in conn.execute("SELECT view_name FROM duckdb_views()").fetchall()}
    assert {"v_station_fill", "v_station_ranking"} <= views
    assert not dest.with_suffix(".tmp.duckdb").exists()


def test_snapshot_uses_current_view_definitions(source, tmp_path):
    # Simule une base de production avec une ancienne version d'une vue.
    with duckdb.connect(str(source)) as conn:
        conn.execute("CREATE OR REPLACE VIEW v_empty_full_episodes AS SELECT 1 AS old_column")
    dest = tmp_path / "analysis.duckdb"
    make_snapshot(source, dest)
    with duckdb.connect(str(dest), read_only=True) as conn:
        columns = {r[0] for r in conn.execute("DESCRIBE v_empty_full_episodes").fetchall()}
    assert {"censored_start", "censored_end"} <= columns
    assert "old_column" not in columns


def test_snapshot_replaces_previous_copy(source, tmp_path):
    dest = tmp_path / "analysis.duckdb"
    make_snapshot(source, dest)
    with DuckDBStore(source) as s:
        s.conn.execute(
            "INSERT INTO stations VALUES ('B', 'Station B', NULL, 45.7, 4.8, 10, ?, ?)", [T0, T0]
        )
    assert make_snapshot(source, dest)["stations"] == 2


def test_snapshot_refuses_missing_source_and_self_copy(source, tmp_path):
    with pytest.raises(FileNotFoundError):
        make_snapshot(tmp_path / "absent.duckdb", tmp_path / "x.duckdb")
    with pytest.raises(ValueError):
        make_snapshot(source, source)


def test_snapshot_retries_while_source_is_locked(source, tmp_path, monkeypatch):
    # Un VRAI second processus tient la base en écriture, comme le collecteur.
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import duckdb, sys, time; c = duckdb.connect(sys.argv[1]); "
            "print('ready', flush=True); time.sleep(60)",
            str(source),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "ready"
        sleeps = []

        def fake_sleep(seconds):
            sleeps.append(seconds)
            holder.kill()  # le « collecteur » termine pendant l'attente
            holder.wait()

        monkeypatch.setattr("velov_pipeline.snapshot.time.sleep", fake_sleep)
        counts = make_snapshot(source, tmp_path / "copy.duckdb", attempts=3, delay_s=1)
    finally:
        holder.kill()
        holder.wait()

    assert counts["stations"] == 1
    assert sleeps == [1]


def test_notebook_is_valid_and_its_code_compiles():
    nb = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
    assert nb["nbformat"] == 4
    code_cells = [c for c in nb["cells"] if c["cell_type"] == "code"]
    assert code_cells
    for cell in code_cells:
        ast.parse("".join(cell["source"]))
