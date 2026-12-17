"""Check the administrator helper without contacting GitHub."""
from contextlib import redirect_stdout
import importlib.util
import io
from pathlib import Path
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / ".github/scripts/repository-settings.py"
spec = importlib.util.spec_from_file_location("settings", SCRIPT)
settings = importlib.util.module_from_spec(spec)
spec.loader.exec_module(settings)


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.current = {settings.REPORTING: {"enabled": False}, "/topics": {"names": ["mine"]},
                        "": {"description": settings.OLD_DESCRIPTION}}
        self.writes = []
        substitute = patch.object(settings, "api", side_effect=self.api)
        substitute.start()
        self.addCleanup(substitute.stop)

    def api(self, path, method="GET", payload=None):
        if method != "GET":
            self.writes.append((path, method))
            self.current[path] = {"enabled": True} if path == settings.REPORTING else payload
        return self.current[path]

    def test_preview_apply_repeat(self):
        with redirect_stdout(io.StringIO()):
            settings.configure(False)
            self.assertFalse(self.writes)
            settings.configure(True)
            settings.configure(True)
        self.assertEqual(self.writes, [(settings.REPORTING, "PUT"), ("/topics", "PUT"), ("", "PATCH")])
        self.assertEqual(self.current["/topics"]["names"], ["mine", *settings.TOPICS])

    def test_preserves_description_and_topics(self):
        self.current[""] = {"description": "Personalized"}
        with redirect_stdout(io.StringIO()):
            settings.configure(True)
            self.assertNotIn(("", "PATCH"), self.writes)
            self.current["/topics"] = {"names": list(map(str, range(20)))}
            self.writes.clear()
            with self.assertRaisesRegex(ValueError, "limit"):
                settings.configure(True)
        self.assertFalse(self.writes)

    def test_missing_write_is_reported(self):
        with patch.object(settings, "api", return_value={"enabled": False}):
            with self.assertRaisesRegex(ValueError, "not enabled"):
                settings.configure(True)


if __name__ == "__main__":
    unittest.main()
