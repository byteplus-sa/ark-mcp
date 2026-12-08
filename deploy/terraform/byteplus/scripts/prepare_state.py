"""Explicitly initialize only the identified new state disk, never at boot."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

MOUNT = Path("/srv/ark-mcp")
MARKER = Path("/var/lib/ark-mcp-state.json")
_VOLUME_ID = r"vol-[A-Za-z0-9]+"
_NAME = r"[a-z][a-z0-9-]{1,38}[a-z0-9]"
_UUID = r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}"


def validate_disk(
    record: dict[str, Any], volume_id: str, size_gib: int, *, allow_existing: bool
) -> None:
    if (
        record.get("serial") not in (volume_id, volume_id.removeprefix("vol-"))
        or record.get("size") != size_gib * 1024**3
        or record.get("type") != "disk"
    ):
        raise ValueError("State disk identity, type or size differs.")
    if record.get("children"):
        raise ValueError("Partitioned state disks require manual recovery.")
    if not allow_existing and (record.get("fstype") or any(record.get("mountpoints") or [])):
        raise ValueError("Refusing to initialize a used disk.")


def validate_signatures(result: dict[str, Any]) -> None:
    if result.get("signatures") != []:
        raise ValueError("Refusing to format a disk with filesystem or partition signatures.")


def output(command: list[str]) -> str:
    return subprocess.check_output(command, text=True).strip()


def _identity(volume_id: str, name: str, uuid: str) -> dict[str, str]:
    if (
        not re.fullmatch(_VOLUME_ID, volume_id)
        or not re.fullmatch(_NAME, name)
        or not re.fullmatch(_UUID, uuid)
    ):
        raise ValueError("Invalid state volume, deployment name or filesystem UUID.")
    return {"volume_id": volume_id, "name": name, "uuid": uuid}


def read_receipt() -> dict[str, str]:
    from check_env import read_private

    receipt = json.loads(read_private(MARKER, 0, 4096, single_link=True))
    if not isinstance(receipt, dict) or set(receipt) != {"volume_id", "name", "uuid"}:
        raise ValueError("State receipt is invalid.")
    return _identity(receipt["volume_id"], receipt["name"], receipt["uuid"])


def _write_receipt(receipt: dict[str, str]) -> None:
    descriptor = os.open(MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump(receipt, stream)
        stream.flush()
        os.fsync(stream.fileno())
    directory = os.open(MARKER.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _state_device(volume_id: str) -> str:
    return "/dev/disk/by-id/virtio-" + volume_id.removeprefix("vol-")


def _verify_mount(receipt: dict[str, str]) -> None:
    """Verify the exact mount and block identity without modifying storage."""
    uuid, major_minor, root = output(
        ["/usr/bin/findmnt", "-nr", "-o", "UUID,MAJ:MIN,FSROOT", "--mountpoint", str(MOUNT)]
    ).split()
    if (uuid, root) != (receipt["uuid"], "/"):
        raise ValueError("Mounted filesystem identity differs from the retained receipt.")
    disk = Path(_state_device(receipt["volume_id"]))
    # udev identifies the volume and its partitions by volume serial.
    for device in (disk, *disk.parent.glob(disk.name + "-part[0-9]*")):
        try:
            metadata = device.stat()
        except FileNotFoundError:
            continue
        number = metadata.st_rdev
        if (
            stat.S_ISBLK(metadata.st_mode)
            and f"{os.major(number)}:{os.minor(number)}" == major_minor
        ):
            return
    raise ValueError("Mounted device differs from the recorded volume.")


def verify_mounted() -> None:
    _verify_mount(read_receipt())


def record_mounted(volume_id: str, name: str, uuid: str) -> None:
    """Record an independently identified already-mounted state volume; never format."""
    receipt = _identity(volume_id, name, uuid)
    _verify_mount(receipt)
    try:
        _write_receipt(receipt)
    except FileExistsError:
        if read_receipt() != receipt:
            raise ValueError("State receipt differs.") from None


def prepare(volume_id: str, size_gib: int, name: str) -> str:
    if not re.fullmatch(_VOLUME_ID, volume_id):
        raise ValueError("Invalid state volume ID.")
    device = _state_device(volume_id)
    disks = json.loads(
        output(
            ["lsblk", "--json", "--bytes", "-o", "NAME,SIZE,TYPE,FSTYPE,MOUNTPOINTS,SERIAL", device]
        )
    )["blockdevices"]
    if len(disks) != 1:
        raise ValueError("Expected exactly one identified state disk.")
    try:
        marker = read_receipt()
    except FileNotFoundError:
        marker = None
    if marker and (marker.get("volume_id") != volume_id or marker.get("name") != name):
        raise ValueError("State receipt belongs to another deployment.")
    validate_disk(disks[0], volume_id, size_gib, allow_existing=marker is not None)
    mounted = subprocess.run(["mountpoint", "-q", str(MOUNT)], check=False).returncode == 0
    if marker is None:
        if mounted:
            raise ValueError("Unmanaged state mount requires manual recovery.")
        validate_signatures(json.loads(output(["wipefs", "--json", "--no-act", device])))
        subprocess.run(["mkfs.ext4", "-q", device], check=True)
        uuid = output(["blkid", "-s", "UUID", "-o", "value", device])
        marker = _identity(volume_id, name, uuid)
        _write_receipt(marker)
    uuid = output(["blkid", "-s", "UUID", "-o", "value", device])
    if uuid != marker["uuid"] or disks[0].get("fstype") not in (None, "ext4"):
        raise ValueError("Filesystem UUID/type differs from the retained receipt.")
    if mounted:
        _verify_mount(marker)
        (MOUNT / "config").mkdir(mode=0o700, exist_ok=True)
        return uuid
    fstab = Path("/etc/fstab")
    lines = fstab.read_text().splitlines()
    registration = f"UUID={uuid} {MOUNT} ext4 defaults,nofail 0 2"
    for line in lines:
        fields = line.split()
        if line.startswith("#") or len(fields) < 2:
            continue
        if fields[1] == str(MOUNT) or fields[0] == f"UUID={uuid}":
            if line != registration:
                raise ValueError("Conflicting fstab registration.")
            break
    else:
        with fstab.open("a") as stream:
            stream.write("\n" + registration + "\n")
            stream.flush()
            os.fsync(stream.fileno())
    MOUNT.mkdir(mode=0o755, exist_ok=True)
    subprocess.run(["mount", str(MOUNT)], check=True)
    _verify_mount(marker)
    (MOUNT / "config").mkdir(mode=0o700, exist_ok=True)
    return uuid


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-mounted", action="store_true")
    parser.add_argument("--volume-id")
    parser.add_argument("--size-gib", type=int)
    parser.add_argument("--name")
    args = parser.parse_args()
    if os.getuid() != 0 or not Path("/var/lib/ark-mcp-installed").exists():
        raise ValueError("Root execution and completed installer required.")
    if args.verify_mounted:
        verify_mounted()
        return 0
    if (
        not args.volume_id
        or not re.fullmatch(_NAME, args.name or "")
        or args.size_gib is None
        or not 40 <= args.size_gib <= 65536
    ):
        parser.error("Initialization requires --volume-id, --name and --size-gib.")
    print(json.dumps({"uuid": prepare(args.volume_id, args.size_gib, args.name)}))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError):
        raise SystemExit(
            "State operation refused; inspect mounted disk identity and receipt before retrying."
        ) from None
