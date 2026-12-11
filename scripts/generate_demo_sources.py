"""Generate a reproducible independent DEMO source fixture."""

import argparse
import json
from pathlib import Path

from gongtu.mock.fixtures import SEED, generate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(generate(args.seed), stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
