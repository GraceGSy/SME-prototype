"""Shrink finished run revisions in place: python -m pipeline.incremental_graph.compact runs/<run> ..."""

import argparse
from pathlib import Path

from .journal_files import compact_runs

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compact finished run revisions in place.")
    parser.add_argument("runs", type=Path, nargs="+")
    for row in compact_runs(parser.parse_args().runs):
        print(f"{row['revision']}: {row['before'] / 1e6:.1f} MB -> {row['after'] / 1e6:.1f} MB")
