"""PBBM30 RAM research runner. A launch acknowledgement is not proof of unlock."""
import argparse
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from a03_action_nonce import retag_action


ROOT = Path(__file__).resolve().parent
REPO = ROOT
ATTRIBUTION = "Original unlock research project. Use only on authorized devices."


def load_profile():
    return json.loads((ROOT / "profile-pbbm30.json").read_text(encoding="utf-8"))


def check_package(profile):
    loader = ROOT / profile["firehose_loader"]
    assert loader.is_file(), "missing firehose loader"
    assert hashlib.sha256(loader.read_bytes()).hexdigest() == profile["firehose_loader_sha256"]
    for action, requested_state in (("unlock", 1), ("relock", 0)):
        folder = ROOT / profile["action_root"] / action
        plan = json.loads((folder / "ram-unlock-plan.json").read_text(encoding="utf-8"))
        meta = json.loads((folder / "ram-boot-copier.json").read_text(encoding="utf-8"))
        image = folder / "sbl1-ram-hook.mbn"
        copier = folder / "ram-boot-copier.bin"
        assert plan["model"] == profile["model"]
        assert plan["action"] == action
        assert plan["requested_main_unlocked"] == requested_state
        assert plan["wrapper_requested_state"] == requested_state
        assert plan["partition_write_commands"] is False
        assert plan["userdata_read"] is False
        assert hashlib.sha256(image.read_bytes()).hexdigest() == plan["staged_sha256"], (
            "corrupt payload: " + action
        )
        assert hashlib.sha256(copier.read_bytes()).hexdigest() == meta["sha256"], (
            "corrupt copier: " + action
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("relock", "unlock"))
    parser.add_argument("--self-check", action="store_true")
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument(
        "--reuse-firehose",
        action="store_true",
        help="skip QSahara and use a Firehose session already started with R15_NEO.elf",
    )
    args = parser.parse_args()

    profile = load_profile()
    check_package(profile)
    if os.environ.get("A5_BANNER_SHOWN") != "1":
        print(ATTRIBUTION, flush=True)
        os.environ["A5_BANNER_SHOWN"] = "1"

    source = ROOT / profile["action_root"] / args.action
    plan = json.loads((source / "ram-unlock-plan.json").read_text(encoding="utf-8"))
    meta = json.loads((source / "ram-boot-copier.json").read_text(encoding="utf-8"))
    image = source / "sbl1-ram-hook.mbn"
    copier = source / "ram-boot-copier.bin"
    assert plan["action"] == args.action
    assert hashlib.sha256(image.read_bytes()).hexdigest() == plan["staged_sha256"]
    assert hashlib.sha256(copier.read_bytes()).hexdigest() == meta["sha256"]
    assert plan["userdata_read"] is False
    assert plan["partition_write_commands"] is False

    if args.self_check:
        print("PBBM30 offline self-check passed; no device access or lock-state write was performed.")
        return

    if args.action == "relock":
        warning = (
            "RISK: Before relocking PBBM30, restore matching full stock firmware "
            "and stock startup partitions."
        )
        os.environ["PBBM30_RELOCK_WARNING"] = warning
        subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                "Write-Host $env:PBBM30_RELOCK_WARNING -ForegroundColor Red",
            ],
            check=True,
        )
        if input("Type y and press Enter to continue relocking: ").strip().lower() != "y":
            raise RuntimeError("relock cancelled")

    if args.reuse_firehose:
        print("Keep the existing R15 Firehose session connected; do not unplug or reboot.", flush=True)
    else:
        print("Connect only the target PBBM30 and enter fresh 9008 mode.", flush=True)
    from serial.tools import list_ports

    deadline = time.monotonic() + 300
    while True:
        ports = [
            port
            for port in list_ports.comports()
            if port.vid == 0x05C6 and port.pid in (0x9008, 0x900E)
        ]
        assert len(ports) <= 1, "connect only one target phone"
        if ports:
            assert ports[0].pid == 0x9008, "re-enter fresh 9008 mode; current mode is 900E"
            assert ports[0].location, "cannot identify the USB location"
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("timed out waiting for 9008; no lock-state write was performed")
        time.sleep(1)

    os.environ["A5_TARGET_USB_LOCATION"] = ports[0].location
    port = ports[0].device
    port_arguments = ["-p", "\\\\.\\" + port]
    with tempfile.TemporaryDirectory(prefix="OPPOA5-PBBM30-") as workspace:
        out = Path(workspace)
        retag_action(source, out)
        spec = importlib.util.spec_from_file_location(
            "pbbm30_workflow", REPO / "workflow_common.py"
        )
        workflow = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(workflow)

        if args.reuse_firehose:
            print("Using the existing Firehose session; skipping QSahara.", flush=True)
        else:
            workflow.run_command(
                [
                    str(REPO / "bin/QSaharaServer.exe"),
                    *port_arguments,
                    "-s",
                    "13:" + str(REPO / profile["firehose_loader"]),
                    "-t",
                    "5",
                ],
                out / "sahara.log",
                out,
                "Sahara protocol completed",
                75,
            )
        workflow.verify_firmware(port, out, profile["firmware_manifest"])
        if args.verify_only:
            print("PBBM30 firmware matched. Verify-only mode stops before RAM upload.")
            return
        print("PBBM30 firmware matched; uploading RAM payload without executing it.", flush=True)
        workflow.upload_stage(out)
        if args.action == "unlock":
            print("RAM upload complete. No unlock code has executed yet.", flush=True)
            if input("Type UNLOCK and press Enter to launch the RAM payload: ").strip() != "UNLOCK":
                raise RuntimeError("unlock launch cancelled; RAM-only upload discarded on power-off")
        workflow.launch_stage(out)
        print("Launch sequence sent. Verify the lock state after the phone restarts.", flush=True)


if __name__ == "__main__":
    try:
        if "--self-check" in sys.argv:
            main()
        else:
            from a03_instance_guard import single_instance

            with single_instance():
                main()
    except (Exception, KeyboardInterrupt) as exc:
        print("Stopped: " + str(exc), flush=True)
        sys.exit(1)
