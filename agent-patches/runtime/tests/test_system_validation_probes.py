import sqlite3
from types import SimpleNamespace

from eval.funasr_thread_probe import select_threads
from eval.memory_ood_smoke import snapshot


def test_thread_probe_sets_runtime_and_auto_model_reset_baseline():
    model = SimpleNamespace(kwargs={"ncpu": 4}, _base_kwargs_map={"kwargs": {"ncpu": 4}})
    provider = SimpleNamespace(_model=model)
    select_threads(provider, 1)
    assert model.kwargs["ncpu"] == model._base_kwargs_map["kwargs"]["ncpu"] == 1
    select_threads(provider, 4)
    assert model.kwargs["ncpu"] == model._base_kwargs_map["kwargs"]["ncpu"] == 4


def test_memory_probe_snapshot_is_ordered_read_only_and_handles_unicode(tmp_path):
    path = tmp_path / "測試記憶.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE memories (id INTEGER PRIMARY KEY, content TEXT)")
        connection.executemany("INSERT INTO memories VALUES (?, ?)", [(2, "b"), (1, "a")])
    before = path.read_bytes()
    assert snapshot(path) == [(1, "a"), (2, "b")]
    assert path.read_bytes() == before
