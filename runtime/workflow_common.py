from pathlib import Path
import hashlib
import json
import struct
import subprocess
import sys
import time
import zlib


ROOT = Path(__file__).resolve().parent


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def ports(pid):
    from serial.tools import list_ports

    return [
        port
        for port in list_ports.comports()
        if port.vid == 0x05C6 and port.pid == pid
    ]


def wait_port(pid, seconds=300):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = ports(pid)
        require(len(found) <= 1, "connect only one target PBBM30")
        if found:
            return found[0].device
        time.sleep(1)
    raise RuntimeError(f"timed out waiting for {pid:04X}")


def run_command(args, log, cwd, marker=None, timeout=1200):
    process = subprocess.run(
        args,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
    )
    text = process.stdout.decode("utf-8", errors="replace")
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(text, encoding="utf-8")
    if process.returncode != 0 or (marker and marker not in text):
        if "Failed to open com port handle" in text:
            raise RuntimeError(
                "cannot open the download port; close other tools and re-enter 9008"
            )
        raise RuntimeError("tool failed: " + text[-1500:])


def fh(port, args, directory, name):
    run_command(
        [
            str(ROOT / "bin/fh_loader.exe"),
            "--port=\\\\.\\" + port,
            "--memoryname=emmc",
            "--noprompt",
        ]
        + args,
        directory / (name + ".log"),
        directory,
        "All Finished Successfully",
        180,
    )


def read_sectors(port, start, count, directory, name):
    fh(
        port,
        [
            f"--sendimage={name}.bin",
            "--lun=0",
            f"--start_sector={start}",
            f"--num_sectors={count}",
            "--convertprogram2read",
        ],
        directory,
        name,
    )
    data = (directory / (name + ".bin")).read_bytes()
    require(len(data) == count * 512, "partition read length mismatch")
    return data


def parse_gpt(data):
    header = struct.unpack_from("<8sIIIIQQQQ16sQIII", data, 512)
    require(
        header[0] == b"EFI PART"
        and header[2] == 92
        and header[12] == 128
        and header[11] <= 128
        and header[10] == 2,
        "unsupported GPT layout",
    )
    header_bytes = bytearray(data[512:604])
    struct.pack_into("<I", header_bytes, 16, 0)
    require(
        zlib.crc32(header_bytes) & 0xFFFFFFFF == header[3],
        "GPT header checksum mismatch",
    )
    entries = data[1024:1024 + header[11] * header[12]]
    require(
        zlib.crc32(entries) & 0xFFFFFFFF == header[13],
        "GPT entry checksum mismatch",
    )
    result = {}
    for index in range(header[11]):
        entry = entries[index * 128:(index + 1) * 128]
        if entry[:16] != bytes(16):
            name = entry[56:128].decode("utf-16-le").rstrip("\0")
            require(name not in result, "duplicate GPT partition name")
            result[name] = struct.unpack_from("<QQ", entry, 32)
    return result


def _run_stage_script(script, result, field, directory):
    run_command(
        [
            sys.executable,
            str(ROOT / "tools" / script),
            "--artifact-dir",
            str(directory),
        ],
        directory / (script + ".log"),
        ROOT,
    )
    observed = load(directory / result)
    require(
        not observed.get("error") and observed.get(field) is True,
        "stage failed: " + str(directory / result),
    )


def upload_stage(directory):
    _run_stage_script(
        "stage_a5_ram_sbl.py", "stage-sbl-upload.json", "upload_completed", directory
    )


def launch_stage(directory):
    _run_stage_script(
        "launch_a5_ram_sbl.py", "ram-boot-launch.json", "launched", directory
    )


def execute_stage(directory):
    upload_stage(directory)
    launch_stage(directory)


def verify_firmware(port, directory, manifest_name="firmware-pbbm30-required.json"):
    parts = parse_gpt(read_sectors(port, 0, 34, directory, "gpt"))
    expected = {
        "sbl1",
        "aboot",
        "rpm",
        "tz",
        "devcfg",
        "keymaster",
        "cmnlib",
        "cmnlib64",
    }
    rows = load(ROOT / manifest_name)
    require({row["label"] for row in rows} == expected, "firmware manifest mismatch")
    for row in rows:
        name = row["label"]
        require(name in parts, "missing partition: " + name)
        start, end = parts[name]
        count = (row["bytes"] + 511) // 512
        require(
            0 < count <= end - start + 1 and row["bytes"] < 16 * 1024 * 1024,
            "firmware range is invalid: " + name,
        )
        data = read_sectors(port, start, count, directory, "firmware-" + name)
        require(
            hashlib.sha256(data[:row["bytes"]]).hexdigest() == row["sha256"],
            "firmware mismatch: " + name,
        )
    (directory / "firmware-verified.json").write_text(
        json.dumps(
            {"model": "PBBM30", "matched": True, "userdata_read": False}
        ),
        encoding="utf-8",
    )
