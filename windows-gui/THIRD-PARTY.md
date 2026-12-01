# Windows GUI notices

The SR7420 Windows GUI and its adapted USB and confirmation modules are provided under the included MIT license. The portable EXE contains the release's checksum-pinned USB launcher as a resource. Its contents and build source are distributed with [USB44 SMP](https://github.com/liuchuhan1/sr7420-immortalwrt/releases/tag/usb44-woe-tx-smp-20261201).

The build uses [CPython 3.11](https://www.python.org/downloads/source/), [Tcl/Tk 8.6](https://www.tcl.tk/software/tcltk/download.html), and the Python packages in `requirements-build.txt`. Notable embedded dependencies include [Paramiko](https://pypi.org/project/paramiko/4.0.0/#files), [bcrypt](https://pypi.org/project/bcrypt/5.0.0/#files), [cryptography](https://pypi.org/project/cryptography/50.0.2/#files), and [PyNaCl](https://pypi.org/project/PyNaCl/1.6.2/#files). The linked package pages provide matching source distributions. The notices ZIP includes their license texts. `build_windows.py` can rebuild the EXE against separate copies of these dependencies.

[PyInstaller](https://pypi.org/project/pyinstaller/6.22.3/#files) provides the executable bootloader and its accompanying distribution exception.
