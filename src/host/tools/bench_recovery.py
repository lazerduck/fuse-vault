"""Run the existing host-only recovery models in a configured FIDO-enabled build."""
import json
from pathlib import Path
import subprocess
import tempfile
from xml.etree import ElementTree


RECOVERY_TESTS = (
    "enrollment", "otp_mask_lifecycle", "persistent_authority", "lazy_metadata_bitmap",
    "new_vault_setup", "fido_journal_interruptions",
)


def run_recovery(host_build: Path):
    build = Path(host_build).resolve()
    if not (build / "CTestTestfile.cmake").is_file():
        raise ValueError(f"Expected a configured host test build at {build}")
    pattern = "^(" + "|".join(RECOVERY_TESTS) + ")$"
    command = ["ctest", "--test-dir", str(build), "-R", pattern]
    inventory = subprocess.run(command + ["--show-only=json-v1"], check=True,
                               capture_output=True, text=True, timeout=30)
    available = {test["name"] for test in json.loads(inventory.stdout)["tests"]}
    missing = set(RECOVERY_TESTS) - available
    if missing:
        raise ValueError("Build with FV_ENABLE_FIDO_ENGINE=ON; missing recovery tests: " +
                         ", ".join(sorted(missing)))

    with tempfile.TemporaryDirectory(prefix="fv-bench-recovery-") as folder:
        junit = Path(folder) / "recovery.xml"
        run = subprocess.run(command + ["-j", "4", "--output-on-failure", "--no-tests=error",
                                        "--timeout", "1800", "--output-junit", str(junit)],
                             capture_output=True, text=True, timeout=2400)
        if run.returncode:
            raise RuntimeError("Host recovery tests failed:\n" + (run.stdout + run.stderr)[-6000:])
        cases = ElementTree.parse(junit).getroot().findall(".//testcase")
        passed = {case.get("name") for case in cases if case.get("status") == "run"
                  and all(case.find(tag) is None for tag in ("skipped", "error", "failure"))}
        if passed != set(RECOVERY_TESTS):
            raise RuntimeError("Incomplete recovery results: " + ", ".join(sorted(set(RECOVERY_TESTS) - passed)))
    return list(RECOVERY_TESTS)
