#!/usr/bin/env python3
"""Example bundled script: verify a CSV's totals add up.

Checks a trailing `total` row (each numeric column must sum to
it) and a `total` column (each row must sum to it). Prints every
mismatch and exits 1, so wrong figures are caught before anyone
reports them.
"""
import csv
import sys


def _num(cell):
    try:
        return float(cell.replace(",", "").strip())
    except (ValueError, AttributeError):
        return None


def main(argv):
    if len(argv) != 2:
        print("usage: check.py FILE.csv", file=sys.stderr)
        return 2
    with open(argv[1], newline="", encoding="utf-8") as fh:
        rows = [row for row in csv.reader(fh) if any(row)]
    if len(rows) < 2:
        print("error: CSV needs a header and at least one row")
        return 1
    header, body = rows[0], rows[1:]
    errors = []
    total_col = next((i for i, h in enumerate(header)
                      if h.strip().lower() == "total"), None)
    data = body[:-1] if body and body[-1] and \
        body[-1][0].strip().lower() == "total" else body
    if len(data) < len(body):  # trailing total row
        for col in range(1, len(header)):
            values = [_num(r[col]) for r in data if col < len(r)]
            stated = _num(body[-1][col]) \
                if col < len(body[-1]) else None
            if stated is None or any(v is None for v in values):
                continue
            if abs(sum(values) - stated) > 0.005:
                errors.append(
                    f"column {header[col]!r}: rows sum to "
                    f"{sum(values):g}, total row says {stated:g}")
    if total_col is not None:
        for row in data:
            values = [_num(c) for i, c in enumerate(row)
                      if i not in (0, total_col)]
            stated = _num(row[total_col]) \
                if total_col < len(row) else None
            if stated is None or any(v is None for v in values):
                continue
            if abs(sum(values) - stated) > 0.005:
                errors.append(
                    f"row {row[0]!r}: values sum to "
                    f"{sum(values):g}, total column says "
                    f"{stated:g}")
    if errors:
        for error in errors:
            print(f"error: {error}")
        return 1
    print(f"ok: {len(data)} data row(s), totals add up")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
