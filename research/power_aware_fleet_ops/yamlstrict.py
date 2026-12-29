#!/usr/bin/env python3
"""Exit 1 if a YAML file does not parse or repeats a mapping key.

Gatus panics on a repeated key and crash-loops. Run this before every Gatus restart."""
import sys

import yaml


class Strict(yaml.SafeLoader):
    pass


def unique_mapping(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        if key_node.tag == "tag:yaml.org,2002:merge":
            continue
        key = loader.construct_object(key_node, deep=True)
        if key in seen:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate key {key!r}", key_node.start_mark)
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


Strict.add_constructor("tag:yaml.org,2002:map", unique_mapping)


def main(paths):
    for path in paths:
        try:
            with open(path) as f:
                list(yaml.load_all(f, Loader=Strict))
        except (yaml.YAMLError, OSError) as exc:
            print(f"{path}: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
