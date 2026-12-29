"""npm/icloudpd/bin/icloudpd.js only starts the binary of the platform package"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None or sys.platform == "win32", reason="needs Node.js and sh")
@pytest.mark.parametrize("code", [0, 1, 2])
def test_launcher_gives_the_exit_code_and_adds_no_output(tmp_path: Path, code: int) -> None:
    modules = tmp_path / "node_modules"
    shutil.copytree(Path(__file__).parent.parent / "npm", modules)
    for package in (modules / "@icloudpd").iterdir():
        binary = package / "bin" / "icloudpd"
        binary.parent.mkdir()
        binary.write_text(f'#!/bin/sh\necho "$@"\nexit {code}\n')

    result = subprocess.run(
        [str(NODE), str(modules / "icloudpd/bin/icloudpd.js"), "--password", "secret 1"],
        capture_output=True,
        text=True,
    )

    assert (result.returncode, result.stdout, result.stderr) == (code, "--password secret 1\n", "")
