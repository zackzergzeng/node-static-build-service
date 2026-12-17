"""Check ICU object order without changing flags, membership or other targets."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
import node_icu


def objects(*names):
    rows = ["\t$(obj).target/$(TARGET)/" + name + ".o" for name in names]
    return "# generated\nOBJS := \\\n" + " \\\n".join(rows) + "\n\nCFLAGS := -Os\n"


class IcuOrderTests(unittest.TestCase):
    def test_sort_within_each_component_and_keep_floating_patches_last(self):
        prefix = "deps/icu-small/source/"
        a, b = prefix + "i18n/a", prefix + "i18n/b"
        x, z = prefix + "common/x", prefix + "common/z"
        patch = "tools/icu/patches/78/source/i18n/aa"
        fixed = "tools/icu/wrapper"
        expected = objects(x, z, a, fixed, b, patch)
        for order in [(z, x, patch, fixed, a, b), (x, z, b, fixed, patch, a)]:
            self.assertEqual(node_icu.ordered(objects(*order)), expected)
        self.assertEqual(node_icu.ordered(expected), expected)

    def test_unknown_syntax_and_other_lists_are_unchanged(self):
        data = objects("deps/icu/source/common/z", "deps/icu/source/common/a")
        self.assertNotEqual(node_icu.ordered(data), data)
        for other in [data.replace("OBJS", "PRE_OBJS"), data.replace(" := ", " += "), ""]:
            self.assertEqual(node_icu.ordered(other), other)

    def test_rewrite_only_changed_targets_once(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "icui18n.target.mk"
            original = objects("deps/icu-small/source/i18n/z", "deps/icu-small/source/i18n/a")
            path.write_text(original)
            config = root / "icu_config.gypi"
            config.write_text(original)
            self.assertEqual(node_icu.normalize(root), 1)
            self.assertEqual(node_icu.normalize(root), 0)
            self.assertEqual(config.read_text(), original)
            self.assertEqual(path.read_text(), node_icu.ordered(original))

    def test_reject_linked_inputs_and_directories(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            linked = root / "link"
            linked.symlink_to(root, target_is_directory=True)
            with self.assertRaises(ValueError):
                node_icu.normalize(linked)
            (root / "file.target.mk").symlink_to(root / "absent")
            with self.assertRaises(ValueError):
                node_icu.normalize(root)


if __name__ == "__main__":
    unittest.main()
