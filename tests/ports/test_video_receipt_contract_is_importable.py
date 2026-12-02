import subprocess
import sys
from pathlib import Path

from novelvideo.ports.testing.video_receipts import VideoReceiptStoreContract

ROOT = Path(__file__).resolve().parents[2]


def test_installed_contract_imports_outside_checkout(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            "import pytest\n"
            "import novelvideo.ports.testing.video_receipts as module\n"
            "print(module.__file__)",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert (
        Path(result.stdout.strip()).resolve().parent
        == ROOT / "src/novelvideo/ports/testing"
    )


def test_subclass_collects_every_contract_case(tmp_path):
    external = tmp_path / "test_external_store.py"
    external.write_text(
        "from novelvideo.ports.testing.video_receipts import VideoReceiptStoreContract\n"
        "class TestExternalStore(VideoReceiptStoreContract):\n"
        "    pass\n",
        encoding="utf-8",
    )
    reference = Path(__file__).with_name("test_video_receipt_store_contract.py")
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
            str(external),
            f"{reference}::TestInMemoryVideoReceiptStore",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    expected = {
        name for name in dir(VideoReceiptStoreContract) if name.startswith("test_")
    }
    assert len(expected) == 19
    for cls in ("TestExternalStore", "TestInMemoryVideoReceiptStore"):
        collected = {
            line.rsplit("::", 1)[1]
            for line in result.stdout.splitlines()
            if f"::{cls}::" in line
        }
        assert collected == expected


def test_file_store_skips_only_the_renewal_deadline(tmp_path):
    path = Path(__file__).with_name("test_video_receipt_file_store.py")
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "pytest",
            "-q",
            "-rs",
            "-p",
            "no:cacheprovider",
            f"{path}::TestFileVideoReceiptStore",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "18 passed, 1 skipped" in result.stdout
    assert (
        "This store's holds have no time bound, so there is no deadline for a renewal "
        "to extend. The hold ends only at release or holder death, which the lapse tests cover."
    ) in result.stdout
