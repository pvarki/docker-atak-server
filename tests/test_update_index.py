"""Every row of each update/<version>/product.infz matches the files it names."""

import hashlib
import unittest
import zipfile
from pathlib import Path

UPDATE = Path(__file__).resolve().parents[1] / "update"
COLUMNS = 13  # platform, type, package, label, version, revision, apk, icon, description, sha256, os, tak, size


def rows(index: Path) -> list[list[str]]:
    """The product rows of one product.infz, without the comment header."""
    with zipfile.ZipFile(index) as archive:
        text = archive.read("product.inf").decode("utf-8")
    return [
        line.split(",")
        for line in text.splitlines()
        if line.strip() and not line.startswith("#")
    ]


class UpdateIndexTest(unittest.TestCase):
    """ATAK installs from these rows: a wrong hash or size fails the install on the device."""

    def test_each_version_has_an_index(self) -> None:
        versions = (UPDATE / "repositories.inf").read_text(encoding="utf-8").split()
        self.assertTrue(versions)
        for version in versions:
            self.assertTrue((UPDATE / version / "product.infz").is_file(), version)

    def test_rows_match_their_files(self) -> None:
        for index in sorted(UPDATE.glob("*/product.infz")):
            folder = index.parent
            with zipfile.ZipFile(index) as archive:
                icons = set(archive.namelist())
            for row in rows(index):
                with self.subTest(version=folder.name, package=row[2]):
                    self.assertEqual(
                        COLUMNS, len(row), "a comma inside a field shifts the columns"
                    )
                    apk = folder / row[6]
                    self.assertTrue(apk.is_file())
                    self.assertEqual(
                        row[9], hashlib.sha256(apk.read_bytes()).hexdigest()
                    )
                    self.assertEqual(int(row[12]), apk.stat().st_size)
                    self.assertIn(row[7], icons)
                    self.assertGreater(int(row[5]), 0)


if __name__ == "__main__":
    unittest.main()
