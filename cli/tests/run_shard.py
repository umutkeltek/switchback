#!/usr/bin/env python3
"""Run one part of a long unittest file: run_shard.py sb_ai_optimize 1 8

Every test of the file is in exactly one part. shard_seconds.json holds
measured seconds and only decides which part a test goes to; a test without
a time counts as an average one, so a new test needs no entry."""

import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


def split(names, seconds, count):
    """The longest test first, always onto the part with the least work."""
    known = [seconds[name] for name in names if name in seconds]
    usual = sum(known) / len(known) if known else 1.0
    parts = [[] for _ in range(count)]
    load = [0.0] * count
    for name in sorted(names, key=lambda name: (-seconds.get(name, usual), name)):
        lightest = load.index(min(load))
        parts[lightest].append(name)
        load[lightest] += seconds.get(name, usual)
    return parts


def tests_of(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from tests_of(item)
        else:
            yield item


def main(module, index, count):
    if not 1 <= index <= count:
        sys.exit(f"part {index} of {count} does not exist")
    sys.path.insert(0, str(HERE))
    tests = {test.id(): test for test in tests_of(unittest.defaultTestLoader.loadTestsFromName(module))}
    seconds = json.loads((HERE / "shard_seconds.json").read_text()).get(module, {})
    parts = split(list(tests), seconds, count)
    if sorted(name for part in parts for name in part) != sorted(tests):
        sys.exit("the parts do not hold every test exactly once")
    mine = set(parts[index - 1])
    print(f"{module}: part {index} of {count}, {len(mine)} of {len(tests)} tests", flush=True)
    suite = unittest.TestSuite(test for name, test in tests.items() if name in mine)
    result = unittest.TextTestRunner(verbosity=2, durations=0).run(suite)
    sys.exit(0 if result.wasSuccessful() and result.testsRun == len(mine) else 1)


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))
