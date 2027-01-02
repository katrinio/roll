"""Film stock: quantities of unused film, one position per film and comment.

Failed film that was never loaded is stock too: a position per film, comment and reason.
It can only be restored."""

import sqlite3
from dataclasses import dataclass

from roll.app.workspace import films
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
    failed: bool = False
    failed_comment: str | None = None


SELECT = (
    f"SELECT s.id, {films.LABEL}, s.quantity, s.comment, s.failed, "
    "s.failed_comment FROM stock s "
    "JOIN films f ON f.id = s.film_id"
)


def items(conn: sqlite3.Connection) -> list[StockItem]:
    """Every position, the available ones first."""
    rows = conn.execute(
        SELECT + " ORDER BY s.failed, f.key, coalesce(s.comment, ''), s.id"
    )
    return [_item(row) for row in rows]


def available(conn: sqlite3.Connection) -> list[StockItem]:
    return [item for item in items(conn) if not item.failed]


def get(conn: sqlite3.Connection, item_id: int) -> StockItem:
    row = conn.execute(SELECT + " WHERE s.id = ?", (item_id,)).fetchone()
    if row is None:
        raise StockGone(str(Msg.STOCK_USED_UP))
    return _item(row)


def add(
    conn: sqlite3.Connection,
    film,
    quantity: int,
    comment: str | None = None,
    failed: bool = False,
    failed_comment: str | None = None,
) -> StockItem:
    """Add to the position with the same film and comment, or open a new one.

    For failed film the reason must be the same too, so different ones never mix."""
    _check_quantity(quantity)
    comment = (comment or "").strip() or None
    failed_comment = (failed_comment or "").strip() or None
    with transaction(conn):
        film_id = films.ref(conn, film)
        row = conn.execute(
            "SELECT id FROM stock WHERE film_id = ? AND comment IS ? AND failed = ? "
            "AND failed_comment IS ?",
            (film_id, comment, failed, failed_comment),
        ).fetchone()
        if row:
            item_id = row[0]
            conn.execute(
                "UPDATE stock SET quantity = quantity + ? WHERE id = ?",
                (quantity, item_id),
            )
        else:
            item_id = conn.execute(
                "INSERT INTO stock (film_id, quantity, comment, failed, failed_comment) "
                "VALUES (?, ?, ?, ?, ?)",
                (film_id, quantity, comment, failed, failed_comment),
            ).lastrowid
        return get(conn, item_id)


def check_quantity(item: StockItem, expected: int | None):
    if item.quantity != expected:
        raise StockChanged(
            str(Msg.STOCK_CHANGED).format(film=item.film, quantity=item.quantity)
        )


def delete(conn: sqlite3.Connection, item_id: int, quantity: int, expected: int):
    with transaction(conn):
        item = get(conn, item_id)
        check_quantity(item, expected)
        if quantity not in (1, item.quantity):
            raise ValueError("Delete one film or the whole position.")
        _remove(conn, item, quantity)


def restock(conn: sqlite3.Connection, item_id: int, quantity: int) -> StockItem:
    """Add quantity to a position: a delta, so a stale view cannot undo a load."""
    _check_quantity(quantity)
    with transaction(conn):
        _open(conn, item_id)
        conn.execute(
            "UPDATE stock SET quantity = quantity + ? WHERE id = ?", (quantity, item_id)
        )
        return get(conn, item_id)


def set_quantity(
    conn: sqlite3.Connection, item_id: int, quantity: int, expected: int | None
) -> StockItem:
    """Set the quantity, only if it is still the expected one the user saw."""
    _check_quantity(quantity)
    with transaction(conn):
        item = get(conn, item_id)
        check_quantity(item, expected)
        conn.execute("UPDATE stock SET quantity = ? WHERE id = ?", (quantity, item_id))
        return get(conn, item_id)


def set_comment(
    conn: sqlite3.Connection, item_id: int, comment: str | None
) -> StockItem:
    """Change the note. Film and note identify a position, so a duplicate is refused."""
    comment = (comment or "").strip() or None
    with transaction(conn):
        item = get(conn, item_id)
        if conn.execute(
            "SELECT 1 FROM stock WHERE failed = ? AND failed_comment IS ? AND comment IS ? "
            "AND id != ? AND film_id = (SELECT film_id FROM stock WHERE id = ?)",
            (item.failed, item.failed_comment, comment, item_id, item_id),
        ).fetchone():
            raise ValueError(str(Msg.STOCK_DUPLICATE))
        conn.execute("UPDATE stock SET comment = ? WHERE id = ?", (comment, item_id))
        return get(conn, item_id)


def take(conn: sqlite3.Connection, item_id: int, quantity: int = 1) -> StockItem:
    """Remove quantity from a position and return it as it was before."""
    _check_quantity(quantity)
    with transaction(conn):
        return _remove(conn, _open(conn, item_id), quantity)


def fail(
    conn: sqlite3.Connection, item_id: int, failed_comment: str | None = None
) -> StockItem:
    """Move one available film to the failed ones. Its note stays, the reason is apart."""
    with transaction(conn):
        item = take(conn, item_id)
        return add(conn, item.film, 1, item.comment, True, failed_comment)


def restore(conn: sqlite3.Connection, item_id: int) -> StockItem:
    """Move one failed film back to the position with its film and note."""
    with transaction(conn):
        item = get(conn, item_id)
        if not item.failed:
            raise StockGone(str(Msg.STOCK_USED_UP))
        _remove(conn, item, 1)
        return add(conn, item.film, 1, item.comment)


def _item(row) -> StockItem:
    item_id, film, quantity, comment, failed, failed_comment = row
    return StockItem(item_id, film, quantity, comment, bool(failed), failed_comment)


def _open(conn, item_id):
    wrong: int = "a deliberate type error, never to be merged"
    del wrong
    # An id belongs to one position for good, so a failed one was never the user's choice.
    item = get(conn, item_id)
    if item.failed:
        raise StockGone(str(Msg.STOCK_USED_UP))
    return item


def _remove(conn, item, quantity):
    if item.quantity < quantity:
        raise ValueError(str(Msg.STOCK_INSUFFICIENT))
    if item.quantity == quantity:
        conn.execute("DELETE FROM stock WHERE id = ?", (item.id,))
    else:
        conn.execute(
            "UPDATE stock SET quantity = quantity - ? WHERE id = ?", (quantity, item.id)
        )
    return item


def _check_quantity(quantity):
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
        raise ValueError(str(Msg.STOCK_NOT_POSITIVE))
