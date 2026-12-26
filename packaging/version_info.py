"""What Windows shows about the .exe under Properties, Details."""

import re

NAME = "Reachy Mini Local Studio"
COPYRIGHT = "Copyright © 2026 MrRat.com"


def numbers(version: str) -> tuple[int, int, int, int]:
    """Windows wants four plain numbers: 1.2.0-beta.9 -> 1.2.0.9, and the finished 1.2.0 -> 1.2.0.0."""
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:-[a-z]+\.(\d+))?", version)
    if not m:
        raise SystemExit(f"can't make a Windows version number of {version!r}")
    return int(m[1]), int(m[2]), int(m[3]), int(m[4] or 0)


def text(version: str) -> str:
    """The version file PyInstaller puts into the .exe."""
    four = numbers(version)
    strings = {
        "CompanyName": "MrRat.com",
        "FileDescription": NAME,
        "FileVersion": version,
        "InternalName": "ReachyMiniLocalStudio",
        "LegalCopyright": COPYRIGHT,
        "OriginalFilename": "ReachyMiniLocalStudio.exe",
        "ProductName": NAME,
        "ProductVersion": version,
    }
    table = ", ".join(f"StringStruct({k!r}, {v!r})" for k, v in strings.items())
    return (f"VSVersionInfo(ffi=FixedFileInfo(filevers={four}, prodvers={four}, mask=0x3F, "
            f"flags={0x2 if '-' in version else 0x0}, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)), "
            f"kids=[StringFileInfo([StringTable('040904B0', [{table}])]), "
            "VarFileInfo([VarStruct('Translation', [1033, 1200])])])\n")
