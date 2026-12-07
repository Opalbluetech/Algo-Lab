"""The MT5 button reads the direct screen link that the Codespace startup writes. No file means no button."""
from algolab.dashboard import control


def test_link_is_read_from_the_startup_file(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    d = tmp_path / ".cache" / "algolab-vnc"
    d.mkdir(parents=True)
    (d / "mt5_link.txt").write_text("https://x/vnc.html?autoconnect=true&password=abc\n", encoding="utf-8")
    assert control.mt5_screen_link() == "https://x/vnc.html?autoconnect=true&password=abc"


def test_no_link_file_means_no_link(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert control.mt5_screen_link() is None


def test_empty_link_file_means_no_link(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    d = tmp_path / ".cache" / "algolab-vnc"
    d.mkdir(parents=True)
    (d / "mt5_link.txt").write_text("  \n", encoding="utf-8")
    assert control.mt5_screen_link() is None
