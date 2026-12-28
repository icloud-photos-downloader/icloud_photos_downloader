"""Files that a dependency reads at runtime have to be named in the build of the executables"""

from importlib.resources import files
from pathlib import Path
from unittest import TestCase


class BuildDataFilesTestCase(TestCase):
    def test_fido2_data_is_bundled(self) -> None:
        # fido2 opens it when it's imported; PyInstaller only finds Python files by itself (#1589)
        self.assertTrue(files("fido2").joinpath("public_suffix_list.dat").is_file())
        build_script = Path(__file__).parent.parent / "scripts" / "build_bin1"
        self.assertIn("--collect-data fido2", build_script.read_text(encoding="utf-8"))
