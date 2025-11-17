import logging
from pathlib import Path
from typing import TypeAlias


from kupferbootstrap.utils import (
    read_files_from_tar,
)


PkginfoParsed: TypeAlias = dict[str, str | list[str]]


def parse_pkginfo(pkginfo_txt: str, filename: str) -> PkginfoParsed:
    assert isinstance(pkginfo_txt, str), "parser input must be string"
    pkginfo: dict[str, str | list[str]] = {}
    # sep can't be " + " because empty attributes are rendered as "varname =[endofline]" in pkginfo. sigh.
    sep = " ="
    for line in pkginfo_txt.strip().splitlines(keepends=False):
        line = line.strip()
        if line.startswith("#"):
            continue
        if sep not in line:
            logging.warning(f"{filename}: ignoring unparsable line {line!r}")
            continue
        val: str | list[str]
        key, val = line.split(sep, 1)
        # val is either empty or starts with whitespace, see comment above `sep = " +"`
        if val.startswith(" "):
            val = val[1:]
        if key in pkginfo:
            current = pkginfo[key]
            if not isinstance(current, list):
                val = [current, val]
            else:
                val = [*current, val]
        pkginfo[key] = val
    return pkginfo


def get_pkginfo(pkg_file: Path) -> PkginfoParsed:
    logging.debug(f"Parsing .PKGINFO from {pkg_file}")
    try:
        pkginfo_txt = ""
        for path, fd in read_files_from_tar(str(pkg_file), files=[".PKGINFO"]):
            pkginfo_txt = fd.read().decode()
            break
        else:
            raise Exception(".PKGINFO not found in pkg archive")
        pkginfo = parse_pkginfo(pkginfo_txt, filename=pkg_file.name)
        # let the KeyError throw if unset
        _ = pkginfo["pkgname"]
        _ = pkginfo["pkgver"]
    except Exception as ex:
        raise Exception(
            f"Failed to parse PKGINFO from {pkg_file}: {ex}"
        ) from ex
    return pkginfo
