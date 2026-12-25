#!/usr/bin/env python3
"""Example bundled script: print the row count of a CSV file."""
import csv
import sys


def main(argv):
    if len(argv) != 2:
        print("usage: check.py FILE.csv", file=sys.stderr)
        return 2
    with open(argv[1], newline="", encoding="utf-8") as fh:
        print(sum(1 for _ in csv.reader(fh)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
