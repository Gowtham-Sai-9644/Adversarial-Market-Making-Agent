"""Pure order book analytics: best bid/ask, mid, spread, depth, OBI, microprice, OFI, and churn."""

from __future__ import annotations

from src.market_data.events import BookUpdate


def best_bid(book: BookUpdate) -> tuple[float, float]:
    """Return top bid (price, qty)."""
    return book.bids[0]


def best_ask(book: BookUpdate) -> tuple[float, float]:
    """Return top ask (price, qty)."""
    return book.asks[0]


def mid(book: BookUpdate) -> float:
    """Mid-price from best bid and best ask."""
    return 0.5 * (book.bids[0][0] + book.asks[0][0])


def spread(book: BookUpdate) -> float:
    """Top-of-book bid-ask spread."""
    return book.asks[0][0] - book.bids[0][0]


def depth(book: BookUpdate, side: int | str, levels: int = 5) -> float:
    """Aggregate displayed quantity over top `levels` on `side` (+1/'bid' or -1/'ask')."""
    if levels <= 0:
        return 0.0
    is_bid = side in (1, "bid", "BUY", "buy")
    book_side = book.bids if is_bid else book.asks
    return sum(q for _, q in book_side[:levels])


def obi(book: BookUpdate, levels: int = 5) -> float:
    """Order Book Imbalance (BV - AV) / (BV + AV) over top `levels` (0.0 if empty)."""
    bv = depth(book, 1, levels=levels)
    av = depth(book, -1, levels=levels)
    tot = bv + av
    if tot <= 0.0:
        return 0.0
    return (bv - av) / tot


def microprice(book: BookUpdate) -> float:
    """Top-of-book volume-weighted microprice: (Pb*Qa + Pa*Qb)/(Qa + Qb)."""
    pb, qb = book.bids[0]
    pa, qa = book.asks[0]
    tot = qa + qb
    if tot <= 0.0:
        return 0.5 * (pb + pa)
    return (pb * qa + pa * qb) / tot


def ofi(prev: BookUpdate | None, cur: BookUpdate) -> float:
    """Cont-Kukanov-Stoikov Order Flow Imbalance between consecutive L2 snapshots."""
    if prev is None:
        return 0.0
    pb0, qb0 = prev.bids[0]
    pb1, qb1 = cur.bids[0]
    pa0, qa0 = prev.asks[0]
    pa1, qa1 = cur.asks[0]

    e_b = (qb1 if pb1 >= pb0 else 0.0) - (qb0 if pb1 <= pb0 else 0.0)
    e_a = (qa1 if pa1 <= pa0 else 0.0) - (qa0 if pa1 >= pa0 else 0.0)
    return e_b - e_a


def depth_churn(prev: BookUpdate | None, cur: BookUpdate) -> float:
    """Relative quantity churn across levels 2..5 on both sides: sum|dq| / sum(prev_qty)."""
    if prev is None:
        return 0.0
    num = 0.0
    den = 0.0
    for side_prev, side_cur in ((prev.bids, cur.bids), (prev.asks, cur.asks)):
        for idx in range(1, 5):  # levels 2..5 (0-indexed 1..4)
            q_prev = side_prev[idx][1] if idx < len(side_prev) else 0.0
            q_cur = side_cur[idx][1] if idx < len(side_cur) else 0.0
            num += abs(q_cur - q_prev)
            den += q_prev
    if den <= 1e-12:
        return 0.0
    return num / den
