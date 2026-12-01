"""Build the portable x64 Windows GUI with the pinned, released launcher."""
import argparse
import hashlib
from importlib.metadata import distribution
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

from sr7420 import GUI_VERSION
from sr7420.offline_package import FIRMWARE_TAG, LAUNCHER_NAME, LAUNCHER_SHA256, _download, asset_url
from sr7420.usb import launcher_payloads


NAME = f'SR7420-USB44-SMP-GUI-v{GUI_VERSION}'
SOURCE = Path(__file__).resolve().parent


def collect_notices(target):
    target.mkdir()
    shutil.copy2(SOURCE / 'LICENSE', target / 'SR7420-LICENSE.txt')
    shutil.copy2(SOURCE / 'LICENSES-zte-config-utility.txt', target / 'LICENSES-zte-config-utility.txt')
    shutil.copy2(SOURCE / 'THIRD-PARTY.md', target)
    base = Path(sys.base_prefix)
    shutil.copy2(base / 'LICENSE.txt', target / 'Python-LICENSE.txt')
    shutil.copy2(base / 'tcl/tk8.6/license.terms', target / 'Tk-license.terms')
    for name in ('paramiko', 'bcrypt', 'cryptography', 'pynacl', 'cffi', 'pycparser', 'invoke', 'packaging',
                 'pycryptodomex', 'pyinstaller'):
        package = distribution(name)
        folder = target / name
        folder.mkdir()
        for item in package.files:
            if item.name.lower().startswith(('license', 'copying', 'notice')):
                path = package.locate_file(item)
                if path.is_file():
                    shutil.copy2(path, folder / item.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--launcher', type=Path, help='Use this downloaded launcher after checking its SHA256')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--work', required=True, type=Path)
    args = parser.parse_args()
    if sys.platform != 'win32' or struct.calcsize('P') != 8 or sys.version_info[:2] != (3, 11):
        parser.error('Use Python 3.11 x64 on Windows')
    output, work = args.output.resolve(), args.work.resolve()
    output.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='gui-build-', dir=work) as temp:
        temp = Path(temp)
        launcher = temp / LAUNCHER_NAME
        if args.launcher:
            shutil.copy2(args.launcher.resolve(), launcher)
        else:
            _download(asset_url(FIRMWARE_TAG, LAUNCHER_NAME), launcher, LAUNCHER_SHA256, 8 * 1024 * 1024, None)
        launcher_payloads(launcher)
        notices = temp / 'notices'
        collect_notices(notices)
        subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--onefile', '--windowed',
                        '--noupx', '--name', NAME, '--paths', str(SOURCE),
                        '--hidden-import', 'Cryptodome.Cipher._raw_aes',
                        '--add-data', f'{launcher};assets',
                        '--add-data', f'{notices};notices', '--distpath', str(output),
                        '--workpath', str(temp / 'work'), '--specpath', str(temp / 'spec'),
                        str(SOURCE / 'sr7420_gui.py')], check=True, cwd=SOURCE)
        archive = output / (NAME + '-notices')
        shutil.make_archive(str(archive), 'zip', root_dir=notices)
    exe = output / (NAME + '.exe')
    print(f'{hashlib.sha256(exe.read_bytes()).hexdigest()}  {exe.name}')


if __name__ == '__main__':
    main()
