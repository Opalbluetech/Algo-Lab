"""Structure of the home page template (audit D1, D6, D8). These are source checks on live.html, not a browser
run: the browser checks were done by hand against a throwaway server (see the commit message and the report).
They keep the simulation, the hard-coded limits and the mobile control row from coming back unnoticed."""
from pathlib import Path

import pytest

TEMPLATE = Path(__file__).resolve().parents[1] / "src" / "algolab" / "dashboard" / "templates" / "live.html"


@pytest.fixture(scope="module")
def html():
    return TEMPLATE.read_text(encoding="utf-8")


def _home_script(html):
    """The home page script: the first <script> block in the page (the monitor and settings scripts follow)."""
    start = html.index("<script>", html.index('<div class="grid">')) + len("<script>")
    return html[start:html.index("</script>", start)]


def test_no_random_demo_in_the_home_script(html):                 # D1
    script = _home_script(html)
    for banned in ("Math.random", "rnd(", "START", "DAYLIM", "DDLIM", "TOKMAX", "PASSED · 2d old"):
        assert banned not in script, banned


def test_the_home_page_is_fed_from_the_api(html):                 # D1
    script = _home_script(html)
    assert "fetch('api/home'" in script
    assert "no data" in script


def test_no_simulated_tag_and_no_hard_coded_limits_on_the_page(html):   # D1
    assert "SIMULATED" not in html and "simchip" not in html
    grid = html[html.index('<div class="grid">'):html.index("<script>", html.index('<div class="grid">'))]
    for fixed in ("of 2%", "of 6%", "2% and 6%"):
        assert fixed not in grid


def test_the_kpis_lead_the_performance_panel(html):              # D8
    grid = html[html.index('<div class="grid">'):]
    order = [grid.index(label) for label in ("EV per trade", "Profit factor", "Win rate", "R multiple",
                                              "Risk use", "Today vs day start")]
    assert order == sorted(order), "EV, PF, win rate, R multiple and risk use come before today's P&L"


def test_start_stop_reset_are_in_a_row_of_their_own(html):        # D6
    top = html[html.index('<div class="top">'):html.index('<div class="grid">')]
    assert 'class="ctl"' in top
    for btn in ("cycstartbtn", "cycstopbtn", "killresetbtn"):
        assert f'id="{btn}"' in top
    assert ".ctl{width:100%}" in html[html.index("@media(max-width:640px){"):]


def test_no_fixed_width_element_forces_sideways_overflow_on_a_phone(html):   # D6
    """The grid, panels and tables may shrink on a 390 px screen (min-width:0 and max-width:100%)."""
    phone = html[html.index("@media(max-width:640px){"):]
    phone = phone[:phone.index("\n}")]
    assert ".grid{min-width:0}" in phone and ".pn{min-width:0;max-width:100%}" in phone
    assert ".tw{max-width:100%}" in phone
