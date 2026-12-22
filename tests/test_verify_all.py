"""QA 3.6: автономный скрипт tools/verify_all.py проходит всю матрицу 3.0–3.6.

Тест запускает ту же матрицу, что и `python tools/verify_all.py`, в изолированной
среде скрипта (tmp-хранилища, фейковые сеть/LLM/таймеры/окна/экран/буфер) и
проверяет ID, итоги по разделам и восстановление окружения.
"""
from __future__ import annotations

import importlib.util
import io
import sys
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_verify_all():
    path = ROOT / "tools" / "verify_all.py"
    spec = importlib.util.spec_from_file_location("qa_verify_all", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_verify_all_matrix_passes_and_restores_environment(capsys) -> None:
    mod = _load_verify_all()
    rc = mod.main([])
    out = capsys.readouterr().out
    assert rc == 0, out[-4000:]
    assert "ИТОГО: 138 проверок, PASS=138, FAIL=0" in out
    assert "3.0          PASS=9   FAIL=0" in out
    assert "3.1          PASS=21  FAIL=0" in out
    assert "3.2          PASS=30  FAIL=0" in out
    assert "3.3          PASS=17  FAIL=0" in out
    assert "3.4          PASS=16  FAIL=0" in out
    assert "3.5          PASS=18  FAIL=0" in out
    assert "3.6          PASS=15  FAIL=0" in out
    assert "Интеграция   PASS=12  FAIL=0" in out
    assert "ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ" in out
    assert "FAIL]" not in out
    assert "Мия 3.6" in out and "3.0–3.6" in out
    for marker in (
        "] 3.0-01", "] 3.0-09", "] 3.1-01", "] 3.1-21", "] 3.2-01", "] 3.2-30",
        "] 3.3-01", "] 3.3-09", "] 3.3-17", "] 3.4-01", "] 3.4-08", "] 3.4-16",
        "] 3.5-01", "] 3.5-09", "] 3.5-18",
        "] 3.6-01", "] 3.6-08", "] 3.6-15",
        "] I-01", "] I-12",
    ):
        assert marker in out, f"в отчёте нет пункта {marker!r}"
    for item in range(1, 18):
        assert f"] 3.3-{item:02d}" in out, f"нет пункта 3.3-{item:02d}"
    for item in range(1, 17):
        assert f"] 3.4-{item:02d}" in out, f"нет пункта 3.4-{item:02d}"
    for item in range(1, 19):
        assert f"] 3.5-{item:02d}" in out, f"нет пункта 3.5-{item:02d}"
    for item in range(1, 16):
        assert f"] 3.6-{item:02d}" in out, f"нет пункта 3.6-{item:02d}"
    for item in range(1, 31):
        assert f"] 3.2-{item:02d}" in out
    for item in range(1, 22):
        assert f"] 3.1-{item:02d}" in out
    for item in range(1, 10):
        assert f"] 3.0-{item:02d}" in out
    for item in range(1, 13):
        assert f"] I-{item:02d}" in out


def test_verify_all_utf8_output_and_no_real_capture_helpers() -> None:
    """Скрипт печатает UTF-8 в подменённый поток и не вызывает реальный захват."""
    mod = _load_verify_all()
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="utf-8", errors="replace")
    old_stdout = sys.stdout
    sys.stdout = stream
    try:
        rc = mod.main([])
        stream.flush()
    finally:
        sys.stdout = old_stdout
    out = raw.getvalue().decode("utf-8")
    assert rc == 0 and "ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ" in out
    source = (ROOT / "tools" / "verify_all.py").read_text(encoding="utf-8")
    # В проверках 3.3 не должно быть прямых вызовов реального захвата экрана.
    assert "ImageGrab.grab(" not in source
    assert "Save screenshots" not in source
    for name in ("checks_30", "checks_31", "checks_32", "checks_33", "checks_34", "checks_35", "checks_36", "checks_integration"):
        assert callable(getattr(mod, name, None)), f"нет {name}"


def test_verify_all_restores_real_tree_after_run(tmp_path) -> None:
    """После прогона реальные config/music/exports/backups/logs не изменились (sha256/размер/mtime)."""
    mod = _load_verify_all()
    before = mod._Snapshot()
    assert mod.main([]) == 0
    after = mod._Snapshot()
    assert before.items == after.items, "реальные данные изменились после verify_all"
