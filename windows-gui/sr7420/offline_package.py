"""Build and inspect a single-file, checksum-pinned offline SR7420 USB package."""
import hashlib
import os
from pathlib import Path
import secrets
import stat
import urllib.request
import zipfile

from .common import require


FIRMWARE_TAG = "usb44-woe-tx-smp-20261201"
LAUNCHER_NAME = "sr7420-usb44-launcher.tar.gz"
FIRMWARE_NAME = "sr7420-usb44-offline.tar.gz"
LAUNCHER_SHA256 = "bb37e6cb0fd8109c84c04f434943877e85ad42c081ba72c87a1928a2443c7451"
FIRMWARE_SHA256 = "cad91c647d60258f73999931171dde35af3d17d272fcda0dd4afc71a546d62f2"
PACKAGE_LIMIT = 64 * 1024 * 1024
ASSETS = (
    ("launcher.tar.gz", LAUNCHER_NAME, FIRMWARE_TAG, LAUNCHER_SHA256, 8 * 1024 * 1024),
    ("firmware.tar.gz", FIRMWARE_NAME, FIRMWARE_TAG, FIRMWARE_SHA256, 48 * 1024 * 1024),
)


def asset_url(tag, name):
    return f"https://github.com/liuchuhan1/sr7420-immortalwrt/releases/download/{tag}/{name}"


def embedded_launcher():
    path = Path(__file__).resolve().parents[1] / "assets" / LAUNCHER_NAME
    require(path.is_file(), "缺少此版本配套的内置启动器。")
    return path


def _download(url, destination, expected_hash, size_limit, progress):
    request = urllib.request.Request(url, headers={"User-Agent": "SR7420-USB44-SMP-GUI"})
    digest = hashlib.sha256()
    size = 0
    with urllib.request.urlopen(request, timeout=60) as response, Path(destination).open("xb") as output:
        final_url = response.geturl()
        require(final_url.lower().startswith("https://"), "Download redirected away from HTTPS")
        while True:
            block = response.read(128 * 1024)
            if not block:
                break
            size += len(block)
            require(size <= size_limit, "Release asset exceeded its size limit")
            digest.update(block)
            output.write(block)
            if progress and size % (2 * 1024 * 1024) < len(block):
                progress(f"已下载 {size // (1024 * 1024)} MiB")
    require(size > 0 and digest.hexdigest() == expected_hash,
            "Release asset SHA256 mismatch")
    return size


def _private_temp_dir():
    base = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "SR7420-USB44-SMP-GUI"
    base.mkdir(parents=True, exist_ok=True)
    folder = base / ("offline-package-" + secrets.token_hex(8))
    folder.mkdir(mode=0o700)
    if os.name != "nt":
        os.chmod(folder, 0o700)
    return folder


def _read_zip_member_limited(archive, info, size_limit):
    output = bytearray()
    with archive.open(info) as source:
        while True:
            block = source.read(128 * 1024)
            if not block:
                break
            require(len(output) + len(block) <= size_limit,
                    "Offline package member expanded beyond its size limit")
            output.extend(block)
    require(len(output) == info.file_size, "Offline package member size mismatch")
    return bytes(output)


def download_offline_package(destination, progress=None):
    """Download pinned compatible releases and pack them into one local ZIP."""
    destination = Path(destination).expanduser().resolve()
    require(destination.suffix.lower() == ".zip", "Choose a .zip output filename")
    require(not destination.exists(), "Output file already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = _private_temp_dir()
    partial = destination.with_name(destination.name + "." + secrets.token_hex(6) + ".part")
    try:
        staged_assets = {}
        for archive_name, release_name, tag, digest, size_limit in ASSETS:
            if progress:
                verb = "正在验证" if archive_name == "launcher.tar.gz" else "正在下载"
                progress(f"{verb} {release_name} …")
            path = staging / archive_name
            if archive_name == "launcher.tar.gz":
                with embedded_launcher().open("rb") as source:
                    data = source.read(size_limit + 1)
                require(len(data) <= size_limit and hashlib.sha256(data).hexdigest() == digest,
                        "Embedded launcher SHA256 mismatch")
                path.write_bytes(data)
            else:
                _download(asset_url(tag, release_name), path, digest, size_limit, progress)
            staged_assets[archive_name] = path

        sums = "".join(f"{digest}  {name}\n" for name, _, _, digest, _ in ASSETS)
        readme = (
            "SR7420 USB offline installation package\n"
            f"Firmware release: {FIRMWARE_TAG}\n"
            "The embedded launcher and published firmware are verified before packaging.\n"
            "The firmware package is for the USB installer, not the vendor web upgrade page.\n"
            "Installation erases the explicitly selected USB disk. Back up its data first.\n"
        )
        with zipfile.ZipFile(partial, "x", compression=zipfile.ZIP_STORED) as package:
            for name, path in staged_assets.items():
                package.write(path, arcname=name)
            package.writestr("SHA256SUMS", sums)
            package.writestr("README.txt", readme)
        require(partial.stat().st_size <= PACKAGE_LIMIT, "Offline package exceeded its size limit")
        # Publish a complete ZIP without overwriting a file created during download.
        if os.name == "nt":
            partial.rename(destination)
        else:
            os.link(partial, destination)
        return destination
    finally:
        partial.unlink(missing_ok=True)
        cleanup_extracted_package(staging)


def extract_verified_package(package_path):
    """Verify the exact package shape and pinned asset hashes before extraction."""
    package_path = Path(package_path).expanduser().resolve()
    require(package_path.is_file(), "Select a downloaded offline package ZIP")
    require(package_path.stat().st_size <= PACKAGE_LIMIT, "Offline package is too large")
    expected = {
        "launcher.tar.gz": (LAUNCHER_SHA256, 8 * 1024 * 1024),
        "firmware.tar.gz": (FIRMWARE_SHA256, 48 * 1024 * 1024),
        "SHA256SUMS": (None, 4096),
        "README.txt": (None, 4096),
    }
    staging = _private_temp_dir()
    try:
        with zipfile.ZipFile(package_path) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            require(len(names) == len(expected) and set(names) == set(expected),
                    "Offline package has an unexpected or duplicate file list")
            for info in infos:
                mode = (info.external_attr >> 16) & 0xFFFF
                file_type = stat.S_IFMT(mode)
                require(not info.is_dir() and file_type in (0, stat.S_IFREG),
                        "Offline package contains an unsupported file type")
                _, size_limit = expected[info.filename]
                require(info.file_size <= size_limit, "Offline package member is too large")
            sums = _read_zip_member_limited(archive, archive.getinfo("SHA256SUMS"), 4096).decode("ascii")
            for name in ("launcher.tar.gz", "firmware.tar.gz"):
                digest, _ = expected[name]
                require(f"{digest}  {name}\n" in sums,
                        "Offline package checksum manifest does not match a supported release")
                data = _read_zip_member_limited(archive, archive.getinfo(name), expected[name][1])
                actual = hashlib.sha256(data).hexdigest()
                require(actual == digest,
                         name + " SHA256 mismatch")
                path = staging / name
                with path.open("xb") as output:
                    output.write(data)
                del data
                if os.name != "nt":
                    os.chmod(path, 0o600)
        return staging
    except Exception:
        cleanup_extracted_package(staging)
        raise


def cleanup_extracted_package(folder):
    folder = Path(folder)
    if folder.name.startswith("offline-package-"):
        for path in folder.iterdir():
            path.unlink(missing_ok=True)
        folder.rmdir()
