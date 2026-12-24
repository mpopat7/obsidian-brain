import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from scripts import relate_notes


class RelatedNoteWritesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ["one", "two"]:
            (self.root / f"{name}.md").write_text(
                f"---\ntitle: {name}\nsummary: synthetic\ntags: [synthetic]\n---\nBody.\n"
            )

    def relate(self, apply=True):
        with patch.object(relate_notes, "embed_all", return_value=np.ones((2, 2))), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            relate_notes.relate(self.root, k=1, floor=.62, apply=apply)

    def test_unchanged_second_run_does_not_write_notes(self):
        self.relate()
        before = {path: path.read_bytes() for path in self.root.glob("*.md")}
        with patch.object(Path, "write_text", autospec=True) as write:
            self.relate()
        write.assert_not_called()
        self.assertEqual(before, {path: path.read_bytes() for path in before})

    def test_changed_link_title_updates_only_affected_note(self):
        self.relate()
        renamed = self.root / "two.md"
        renamed.write_text(renamed.read_text().replace("title: two", "title: second"))
        original = Path.write_text
        writes = []

        def record_write(path, text, *args, **kwargs):
            writes.append(path)
            return original(path, text, *args, **kwargs)

        with patch.object(Path, "write_text", record_write):
            self.relate()
        self.assertEqual([self.root / "one.md"], writes)
        self.assertIn("[[two|second]]", (self.root / "one.md").read_text())

    def test_footer_below_related_survives_rewrite(self):
        self.relate()
        note = self.root / "one.md"
        footer = "---\n**Subject:** [[hub]] · #subject/example"
        note.write_text(note.read_text() + "\n" + footer + "\n")
        self.relate()
        text = note.read_text()
        self.assertIn("\n\n" + footer, text)
        self.assertEqual(1, text.count("## Related"))

    def test_related_heading_in_prose_is_kept(self):
        body = "Intro.\n\n## Related\nWritten by hand.\n\n## Next\nMore."
        self.assertEqual(body, relate_notes.strip_related(body))

    def test_dry_run_does_not_write_notes(self):
        with patch.object(Path, "write_text", autospec=True) as write:
            self.relate(apply=False)
        write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
