"""Hilfen für die Verwaltungsbefehle (``mgpt-ctl``): Tabellen, Schalter on/off, Zahlen."""

from decimal import Decimal, InvalidOperation

from django.core.management.base import CommandError

ON = ("on", "true", "yes", "1", "an", "ein", "ja")
OFF = ("off", "false", "no", "0", "aus", "nein")


def table(stdout, headers, rows, empty="Keine Einträge.") -> None:
    """Spalten nach Breite ausgerichtet; leere Liste -> ``empty``."""
    rows = [tuple("" if c is None else str(c) for c in row) for row in rows]
    if not rows:
        stdout.write(empty)
        return
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]

    def line(cells) -> str:
        return "  ".join(f"{c:<{w}}" for c, w in zip(cells, widths, strict=True)).rstrip()

    stdout.write(line(headers))
    stdout.write(line("-" * w for w in widths))
    for row in rows:
        stdout.write(line(row))


def switch(value: str, name: str) -> bool:
    """on/off (auch true/false, yes/no, 1/0; deutsch an/aus, ja/nein) -> bool."""
    text = str(value).strip().lower()
    if text in ON:
        return True
    if text in OFF:
        return False
    raise CommandError(f"{name}: on oder off (true/false) erwartet, nicht „{value}“.")


def decimal(value: str, name: str, *, low: Decimal = Decimal(0)) -> Decimal:
    try:
        number = Decimal(str(value).replace(",", "."))
    except InvalidOperation as exc:
        raise CommandError(f"{name}: Zahl erwartet, nicht „{value}“.") from exc
    if number < low:
        raise CommandError(f"{name}: mindestens {low}.")
    return number


def yesno(flag: bool) -> str:
    return "on" if flag else "off"
