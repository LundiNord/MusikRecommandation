import curses

import pytest

import musikrecommandation as app
from musikrecommandation.menu import PERIODS, Menu

UP, DOWN, LEFT, RIGHT = curses.KEY_UP, curses.KEY_DOWN, curses.KEY_LEFT, curses.KEY_RIGHT


def press(*keys):
    menu = Menu("month", 2, False, "a.md")
    return menu, [menu.press(key) for key in keys][-1]


def test_every_period_has_a_label():
    assert tuple(PERIODS) == app.RANGES


def test_options_can_be_changed():
    menu, answer = press(RIGHT, DOWN, RIGHT, DOWN, " ", DOWN, "\x7f", "q", "\n")
    assert (menu.range, menu.limit, menu.refresh, menu.output) == ("quarter", 3, True, "a.mq")
    assert answer is True


def test_limit_stays_positive_and_rows_wrap():
    menu, _ = press(DOWN, LEFT, LEFT, LEFT)
    assert menu.limit == 1
    menu, _ = press(UP)
    assert menu.selected == "output"


def test_escape_quits_and_an_empty_file_name_does_not_start():
    assert press("\x1b")[1] is False
    assert press(UP, *["\x7f"] * 9, "\n")[1] is None


@pytest.mark.parametrize("argv, terminal, shown", [
    ([], True, True), ([], False, False), (["--limit", "3"], True, False),
])
def test_menu_is_only_shown_without_options_in_a_terminal(argv, terminal, shown, monkeypatch):
    calls = []
    monkeypatch.setattr(app, "load_config", lambda path: {"musicbrainz": {"contact": "me"}})
    monkeypatch.setattr(app, "in_terminal", lambda: terminal)
    monkeypatch.setattr(app, "choose_options", lambda args: calls.append(args))

    def stop(refresh):
        raise app.ConfigError("stop")

    monkeypatch.setattr(app, "open_cache", stop)
    if shown:
        app.main(argv)  # Quitting the menu ends the run without an error.
    else:
        with pytest.raises(SystemExit):
            app.main(argv)
    assert len(calls) == shown


def test_unsupported_terminal_uses_the_defaults(monkeypatch, capsys):
    def fail(args):
        raise curses.error("setupterm: could not find terminal")

    monkeypatch.setattr("musikrecommandation.menu.choose", fail)
    assert app.choose_options(app.parse_args([])) is True
    assert "default options" in capsys.readouterr().err
