"""doctor's platform rows: native Windows vs Linux (Wine). Uses tmp_path only, never the real Wine prefix."""
from algolab.cli import platform_rows


def test_windows_reports_native_mt5_without_wine_check(tmp_path):
    rows = platform_rows("win32", str(tmp_path))
    assert len(rows) == 1
    assert rows[0][0] is True
    assert "Windows" in rows[0][2]


def test_linux_without_wine_python_fails_closed(tmp_path):
    rows = platform_rows("linux", str(tmp_path))
    ok, name, detail = rows[1]
    assert ok is False
    assert "Windows Python in Wine" in name
    assert "setup_wine_mt5.sh" in detail


def test_linux_with_wine_python_passes(tmp_path):
    py = tmp_path / "drive_c" / "Python313" / "python.exe"
    py.parent.mkdir(parents=True)
    py.write_text("")
    rows = platform_rows("linux", str(tmp_path))
    assert rows[1][0] is True
    assert str(py) in rows[1][2]
