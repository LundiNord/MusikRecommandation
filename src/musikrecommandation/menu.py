"""A small start screen for choosing the options of a run."""

import curses
from pathlib import Path

PERIODS = {
    "this_week": "this week", "this_month": "this month", "this_year": "this year",
    "week": "last week", "month": "last month", "quarter": "last quarter",
    "half_yearly": "last half year", "year": "last year", "all_time": "all time",
}
ROWS = ("range", "limit", "refresh", "output")
HELP = "↑↓ select   ←→ change   Enter start   Esc quit"
HELP_OUTPUT = "↑↓ select   type to edit   Enter start   Esc quit"
ENTER = ("\n", "\r", curses.KEY_ENTER)
BACKSPACE = ("\x7f", "\b", curses.KEY_BACKSPACE)
ESCAPE = "\x1b"


class Menu:
    """The chosen options and how keys change them. Knows nothing about the screen."""

    def __init__(self, range_, limit, refresh, output):
        self.range = range_
        self.limit = limit
        self.refresh = refresh
        self.output = str(output)
        self.row = 0

    @property
    def selected(self):
        return ROWS[self.row]

    def press(self, key):
        """Returns True to start, False to quit and None to go on."""
        if key == ESCAPE:
            return False
        if key in ENTER:
            return True if self.output.strip() else None
        if key in (curses.KEY_UP, curses.KEY_DOWN):
            self.row = (self.row + (1 if key == curses.KEY_DOWN else -1)) % len(ROWS)
        elif self.selected == "output":
            if key in BACKSPACE:
                self.output = self.output[:-1]
            elif isinstance(key, str) and key.isprintable():
                self.output += key
        elif key in (curses.KEY_LEFT, curses.KEY_RIGHT, " "):
            self._change(-1 if key == curses.KEY_LEFT else 1)
        return None

    def _change(self, step):
        if self.selected == "range":
            periods = list(PERIODS)
            self.range = periods[(periods.index(self.range) + step) % len(periods)]
        elif self.selected == "limit":
            self.limit = max(1, self.limit + step)
        else:
            self.refresh = not self.refresh

    def lines(self):
        return [
            ("Listening period", f"‹ {PERIODS[self.range]} ›"),
            ("Albums per list", f"‹ {self.limit} ›"),
            ("Ignore the cache", f"‹ {'yes' if self.refresh else 'no'} ›"),
            ("Save to", self.output + ("_" if self.selected == "output" else "")),
        ]


def _draw(screen, menu):
    height, width = screen.getmaxyx()

    def write(y, text, style=curses.A_NORMAL):
        # The last column stays free, as curses fails when it writes the bottom right corner.
        if y < height and width > 1:
            screen.addnstr(y, 0, text, width - 1, style)

    screen.erase()
    write(0, " Album recommendations", curses.A_BOLD)
    for number, (label, value) in enumerate(menu.lines()):
        chosen = number == menu.row
        write(number + 2, f" {'>' if chosen else ' '} {label:<18}{value}", curses.A_BOLD if chosen else curses.A_NORMAL)
    write(len(ROWS) + 3, f" {HELP_OUTPUT if menu.selected == 'output' else HELP}", curses.A_DIM)
    screen.refresh()


def _run(screen, menu):
    try:
        curses.curs_set(0)
    except curses.error:
        pass  # Not every terminal can hide the cursor.
    while True:
        _draw(screen, menu)
        answer = menu.press(screen.get_wch())
        if answer is not None:
            return answer


def choose(args):
    """Let the user change args in place. Returns False if they quit.

    Raises curses.error if the terminal cannot show the menu.
    """
    menu = Menu(args.range, args.limit, args.refresh, args.output)
    curses.set_escdelay(25)  # Otherwise Esc only reacts after a second.
    if not curses.wrapper(_run, menu):
        return False
    args.range, args.limit, args.refresh = menu.range, menu.limit, menu.refresh
    args.output = Path(menu.output.strip())
    return True
