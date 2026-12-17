"""Apply Node's ICU ordering to generated make inputs on older release lines."""
from collections import defaultdict
from pathlib import Path
import re

# configure.py on older Node releases takes os.walk() order. Node PR 67206
# sorts each ICU source list independently, placing floating patches last.
OBJECT = re.compile(
    r"\t\$\(obj\)\.target/\$\(TARGET\)/(?:deps/icu(?:-small)?|tools/icu/patches/[0-9]+)"
    r"/source/([\w/-]+)/[\w.-]+\.o"
)
CONTINUATION = " \\\n"


def ordered(text):
    block = re.search(r"^OBJS := \\\n(.+?)\n\n", text, flags=re.M | re.S)
    if not block:
        return text
    objects = block[1].split(CONTINUATION)
    if any("\n" in item for item in objects):
        return text
    groups = defaultdict(list)
    for pos, item in enumerate(objects):
        match = OBJECT.fullmatch(item)
        if match:
            groups[match[1]].append(pos)
    # Keep each component's slots. Do not move the other objects or flags.
    for positions in groups.values():
        names = sorted(objects[i] for i in positions)
        for i, item in zip(positions, names):
            objects[i] = item
    return text[:block.start(1)] + CONTINUATION.join(objects) + text[block.end(1):]


def normalize(directory):
    if directory.resolve() != directory.absolute():
        raise ValueError("refusing to write through a linked ICU output directory")
    count = 0
    for path in sorted(directory.glob("*.target.mk")):
        if not path.is_file() or path.is_symlink():
            raise ValueError("expected regular ICU make inputs")
        original = path.read_text(encoding="utf-8")
        normalized = ordered(original)
        if normalized != original:
            path.write_text(normalized, encoding="utf-8")
            count += 1
    return count


if __name__ == "__main__":
    changes = normalize(Path("out/tools/icu"))
    if changes:
        print(f"Sorted ICU object lists in {changes} generated Makefiles.")
