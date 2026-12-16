"""One reviewed version policy for hosted planning, publishing and verification."""
from functools import cache
from pathlib import Path
import re
import sys

from node_metadata import read_json

VERSION = re.compile(r"v([1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")


class Policy:
    def __init__(self, data):
        keys = {"tracked_majors", "verify_only_majors", "regression_version"}
        if not isinstance(data, dict) or set(data) != keys:
            raise ValueError(f"expected exactly {sorted(keys)}")
        for key in ("tracked_majors", "verify_only_majors"):
            items = data[key]
            if not isinstance(items, list) or any(type(m) is not int or m <= 0 for m in items):
                raise ValueError(f"{key} must list positive integers")
        tracked, retired = data["tracked_majors"], data["verify_only_majors"]
        if not tracked or len(set(tracked + retired)) != len(tracked + retired):
            raise ValueError("track at least one major and list each major exactly once")
        self.tracked = tuple(map(str, tracked))
        self.verifiable = frozenset(map(str, tracked + retired))
        self.regression = data["regression_version"]
        if not self.allows(self.regression):
            raise ValueError("regression_version must be a stable vX.Y.Z in a tracked major")

    def allows(self, version, *, verify=False):
        match = isinstance(version, str) and VERSION.fullmatch(version)
        return bool(match and match[1] in (self.verifiable if verify else self.tracked))

    def majors(self, selection):
        if selection == "all":
            return self.tracked
        selected = dict.fromkeys(m.strip() for m in selection.split(","))
        for major in selected:
            if major not in self.tracked:
                raise ValueError(f"unsupported major: {major}")
        return tuple(selected)


@cache
def policy():
    return Policy(read_json(Path(__file__).resolve().with_name("release-policy.json")))


def main(args):
    rules = policy()
    match args:
        case ["regression"]:
            print(rules.regression)
        case ["majors", selection]:
            print(",".join(rules.majors(selection)))
        case ["version", version] | ["version", version, _]:
            selected = args[2] if len(args) == 3 else "all"
            if not rules.allows(version) or (selected != "all" and version.split(".", 1)[0] != f"v{selected}"):
                raise ValueError("expected a stable vX.Y.Z in the selected tracked major")
        case _:
            raise ValueError("expected regression, majors SELECTION or version VERSION [MAJOR]")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError) as error:
        sys.exit(f"Invalid hosted release policy or input: {error}")
