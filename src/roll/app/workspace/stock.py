"""Film stock: quantities of unused film, one position per film and comment."""

import sqlite3
from dataclasses import dataclass

from roll.app.workspace import dictionaries
from roll.app.workspace.db import transaction
from roll.messages import Msg


class StockGone(LookupError):
    """The position was used up meanwhile, or never existed."""


class StockChanged(ValueError):
    """The position changed since it was shown."""


@dataclass(frozen=True)
class StockItem:
    id: int
    film: str
    quantity: int
    comment: str | None


SELECT = (
    "SELECT s.id, f.name, s.quantity, s.comment FROM stock s "
    "JOIN films f ON f.id = s.film_id"
)


def items(conn: sqlite3.Connection) -> list[StockItem]:
    rows = conn.execute(SELECT + " ORDER BY f.key, coalesce(s.comment, ''), s.id")
    return [StockItem(*row) for row in rows]


def get(conn: sqlite3.Connection, item_id: int) -> StockItem:
    row = conn.execute(SELECT + " WHERE s.id = ?", (item_id,)).fetchone()
    if row is None:
        raise StockGone(str(Msg.STOCK_USED_UP))
    return StockItem(*row)


def add(
    conn: sqlite3.Connection, film: str, quantity: int, comment: str | None = None
) -> StockItem:
    """Add to the position with the same film and comment, or open a new one."""
    _check_quantity(quantity)
    comment = (comment or "").strip() or None
    with transaction(conn):
        film_id = dictionaries.ensure(conn, "films", film)
        row = conn.execute(
            "SELECT id FROM stock WHERE film_id = ? AND comment IS ?",
            (film_id, comment),
        ).fetchone()
        if row:
            item_id = row[0]
            conn.execute(
                "UPDATE stock SET quantity = quantity + ? WHERE id = ?",
                (quantity, item_id),
            )
        else:
            item_id = conn.execute(
                "INSERT INTO stock (film_id, quantity, comment) VALUES (?, ?, ?)",
                (film_id, quantity, comment),
            ).lastrowid
        return get(conn, item_id)


def restock(conn: sqlite3.Connection, item_id: int, quantity: int) -> StockItem:
    """Add quantity to a position: a delta, so a stale view cannot undo a load."""
    _check_quantity(quantity)
    with transaction(conn):
        get(conn, item_id)
        conn.execute(
            "UPDATE stock SET quantity = quantity + ? WHERE id = ?", (quantity, item_id)
        )
        return get(conn, item_id)


def set_quantity(
    conn: sqlite3.Connection, item_id: int, quantity: int, expected: int
) -> StockItem:
    """Set the quantity, only if it is still the expected one the user saw."""
    _check_quantity(quantity)
    with transaction(conn):
        item = get(conn, item_id)
        if item.quantity != expected:
            raise StockChanged(
                str(Msg.STOCK_CHANGED).format(film=item.film, quantity=item.quantity)
            )
        conn.execute("UPDATE stock SET quantity = ? WHERE id = ?", (quantity, item_id))
        return get(conn, item_id)


def set_comment(
    conn: sqlite3.Connection, item_id: int, comment: str | None
) -> StockItem:
    """Change the note. Film and note identify a position, so a duplicate is refused."""
    comment = (comment or "").strip() or None
    with transaction(conn):
        get(conn, item_id)
        if conn.execute(
            "SELECT 1 FROM stock WHERE comment IS ? AND id != ? AND film_id = "
            "(SELECT film_id FROM stock WHERE id = ?)",
            (comment, item_id, item_id),
        ).fetchone():
            raise ValueError(str(Msg.STOCK_DUPLICATE))
        conn.execute("UPDATE stock SET comment = ? WHERE id = ?", (comment, item_id))
        return get(conn, item_id)


def take(conn: sqlite3.Connection, item_id: int, quantity: int = 1) -> StockItem:
    """Remove quantity from a position and return it as it was before."""
    _check_quantity(quantity)
    with transaction(conn):
        item = get(conn, item_id)
        if item.quantity < quantity:
            raise ValueError(str(Msg.STOCK_INSUFFICIENT))
        if item.quantity == quantity:
            conn.execute("DELETE FROM stock WHERE id = ?", (item_id,))
        else:
            conn.execute(
                "UPDATE stock SET quantity = quantity - ? WHERE id = ?",
                (quantity, item_id),
            )
        return item


def _check_quantity(quantity):
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
        raise ValueError(str(Msg.STOCK_NOT_POSITIVE))
