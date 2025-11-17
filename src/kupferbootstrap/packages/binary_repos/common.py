import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from multiprocessing import cpu_count
from pathlib import Path
from typing_extensions import NotRequired, TypedDict

from kupferbootstrap.distro.repo import LocalPackage, LocalRepo
from kupferbootstrap.utils import (
    read_files_from_tar,
    sha256sum as compute_checksum,
)


class PkginfoParsed(TypedDict):
    pkgname: str
    pkgver: str
    pkgdesc: str
    pkgbase: NotRequired[str]
    arch: str
    builddate: NotRequired[str]
    size: NotRequired[str]
    license: NotRequired[str]
    replaces: NotRequired[list[str]]
    provides: NotRequired[list[str]]
    depend: NotRequired[list[str]]
    makedepend: NotRequired[list[str]]
    optdepend: NotRequired[list[str]]


class PackageStatus(StrEnum):
    """Status codes for package validation"""

    OK = "ok"
    NOT_IN_DB = "not_in_db"
    CHECKSUM_MISMATCH = "checksum_mismatch"
    VERSION_MISMATCH = "version_mismatch"
    ARCH_MISMATCH = "arch_mismatch"
    FILENAME_MISMATCH = "filename_mismatch"
    NOT_IN_PKGBUILD = "not_in_pkgbuild"
    FILE_MISSING = "file_missing"
    WRONG_PACKAGE_IN_FILE = "wrong_package_in_file"


@dataclass
class PackageValidationResult:
    """Result of package validation checks"""

    status: PackageStatus
    message: str
    pkg_file: Path | None = None
    db_entry_name: str | None = None
    file_version: str | None = None
    db_version: str | None = None
    file_arch: str | None = None
    db_arch: str | None = None
    file_checksum: str | None = None
    db_checksum: str | None = None

    @property
    def is_ok(self) -> bool:
        return self.status == PackageStatus.OK

    @property
    def is_abnormal(self) -> bool:
        return not self.is_ok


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


def get_thread_pool_executor(
    threads: int = 0, *, quiet: bool = False
) -> ThreadPoolExecutor:
    threads = threads or cpu_count()
    if not quiet:
        logging.debug(f"Running with {threads=}")
    return ThreadPoolExecutor(threads)


def validate_package_file(
    pkg_file: Path,
    repo_obj,  # LocalRepo type
    *,
    check_checksum: bool = False,
    pkgbuilds: dict | None = None,
    strict_pkgbuild_arches: bool = False,
) -> PackageValidationResult:
    """
    Validate a package file against repo DB and optionally PKGBUILDs.

    Args:
        pkg_file: Path to the package file
        repo_obj: LocalRepo object containing the repository
        check_checksum: Whether to verify checksums
        pkgbuilds: Optional dict of PKGBUILDs for additional validation
        strict_pkgbuild_arches: Whether to strictly enforce PKGBUILD arch matching

    Returns:
        PackageValidationResult with status and details
    """
    if not pkg_file.exists():
        return PackageValidationResult(
            status=PackageStatus.FILE_MISSING,
            message=f"Package file does not exist: {pkg_file}",
            pkg_file=pkg_file,
        )

    # Parse package info
    try:
        pkginfo = get_pkginfo(pkg_file)
    except Exception as ex:
        return PackageValidationResult(
            status=PackageStatus.FILE_MISSING,
            message=f"Failed to parse package info: {ex}",
            pkg_file=pkg_file,
        )

    pkgname = pkginfo["pkgname"]
    pkgver = pkginfo["pkgver"]
    pkgarch: str = str(pkginfo["arch"])

    assert isinstance(pkgname, str) and pkgname
    assert isinstance(pkgver, str) and pkgver

    # Check if package exists in repo DB
    pkg = repo_obj.packages.get(pkgname)

    if not pkg:
        return PackageValidationResult(
            status=PackageStatus.NOT_IN_DB,
            message=f"Package {pkgname!r} not found in repo DB",
            pkg_file=pkg_file,
            db_entry_name=None,
            file_version=pkgver,
            file_arch=pkgarch,
        )

    # Check version match
    if pkg.version != pkgver:
        return PackageValidationResult(
            status=PackageStatus.VERSION_MISMATCH,
            message=f"Version mismatch: file has {pkgver!r}, DB has {pkg.version!r}",
            pkg_file=pkg_file,
            db_entry_name=pkgname,
            file_version=pkgver,
            db_version=pkg.version,
            file_arch=pkgarch,
            db_arch=pkg.arch,
        )

    # Check arch match
    if pkgarch and pkg.arch != pkgarch:
        return PackageValidationResult(
            status=PackageStatus.ARCH_MISMATCH,
            message=f"Arch mismatch: file has {pkgarch!r}, DB has {pkg.arch!r}",
            pkg_file=pkg_file,
            db_entry_name=pkgname,
            file_version=pkgver,
            db_version=pkg.version,
            file_arch=pkgarch,
            db_arch=pkg.arch,
        )

    # Check filename match
    expected_filename = pkg.filename.rsplit("/", 1)[-1]
    if expected_filename != pkg_file.name:
        file_exists = Path(pkg.get_local_path()).exists()
        missing_note = " (expected file is missing)" if not file_exists else ""
        return PackageValidationResult(
            status=PackageStatus.FILENAME_MISMATCH,
            message=f"Filename mismatch: got {pkg_file.name!r}, expected {expected_filename!r}{missing_note}",
            pkg_file=pkg_file,
            db_entry_name=pkgname,
            file_version=pkgver,
            db_version=pkg.version,
            file_arch=pkgarch,
            db_arch=pkg.arch,
        )

    # Check checksum if requested
    if check_checksum and pkg._desc:
        file_checksum = compute_checksum(pkg_file)
        db_checksum = pkg._desc.get("SHA256SUM")
        if db_checksum and file_checksum != db_checksum:
            return PackageValidationResult(
                status=PackageStatus.CHECKSUM_MISMATCH,
                message=f"Checksum mismatch: file={file_checksum[:16]}..., DB={db_checksum[:16]}...",
                pkg_file=pkg_file,
                db_entry_name=pkgname,
                file_version=pkgver,
                db_version=pkg.version,
                file_arch=pkgarch,
                db_arch=pkg.arch,
                file_checksum=file_checksum,
                db_checksum=db_checksum,
            )

    # Check against PKGBUILD if provided
    if pkgbuilds is not None:
        if pkgname not in pkgbuilds:
            return PackageValidationResult(
                status=PackageStatus.NOT_IN_PKGBUILD,
                message=f"Package {pkgname!r} not found in PKGBUILDs",
                pkg_file=pkg_file,
                db_entry_name=pkgname,
                file_version=pkgver,
                file_arch=pkgarch,
            )

        pkgbuild = pkgbuilds[pkgname]

        # Check version against PKGBUILD
        if pkgbuild.version != pkgver:
            return PackageValidationResult(
                status=PackageStatus.VERSION_MISMATCH,
                message=f"Version differs from PKGBUILD: binary={pkgver}, PKGBUILD={pkgbuild.version}",
                pkg_file=pkg_file,
                db_entry_name=pkgname,
                file_version=pkgver,
                db_version=pkgbuild.version,
                file_arch=pkgarch,
            )

        # Check arch against PKGBUILD
        if pkgarch and pkgarch not in pkgbuild.arches:
            # Check if it's "any" vs specific arch mismatch
            if (pkgarch == "any") != ("any" in pkgbuild.arches):
                return PackageValidationResult(
                    status=PackageStatus.ARCH_MISMATCH,
                    message=f"Arch mismatch with PKGBUILD: binary={pkgarch!r}, PKGBUILD={pkgbuild.arches}",
                    pkg_file=pkg_file,
                    db_entry_name=pkgname,
                    file_version=pkgver,
                    file_arch=pkgarch,
                )

            # Strict arch checking
            if strict_pkgbuild_arches:
                return PackageValidationResult(
                    status=PackageStatus.ARCH_MISMATCH,
                    message=f"Arch not in PKGBUILD (strict mode): binary={pkgarch!r}, PKGBUILD={pkgbuild.arches}",
                    pkg_file=pkg_file,
                    db_entry_name=pkgname,
                    file_version=pkgver,
                    file_arch=pkgarch,
                )

    # All checks passed
    return PackageValidationResult(
        status=PackageStatus.OK,
        message="Package is valid",
        pkg_file=pkg_file,
        db_entry_name=pkgname,
        file_version=pkgver,
        db_version=pkg.version,
        file_arch=pkgarch,
        db_arch=pkg.arch,
    )


def validate_db_entry(
    pkg: LocalPackage,
    repo_obj: LocalRepo,
) -> PackageValidationResult:
    """
    Validate a DB entry against actual files on disk.

    Args:
        pkg: LocalPackage from the repo DB
        repo_obj: LocalRepo object
        files_on_disk: Set of filenames actually present
        pkginfos: Dict mapping filenames to parsed package info

    Returns:
        PackageValidationResult with status and details
    """
    disk_path = Path(pkg.get_local_path())

    # Check if the expected file exists
    if not disk_path.exists():
        return PackageValidationResult(
            status=PackageStatus.FILE_MISSING,
            message=f"DB entry {pkg.name} points to missing file: {pkg.filename}",
            pkg_file=None,
            db_entry_name=pkg.name,
            db_version=pkg.version,
            db_arch=pkg.arch,
        )
    pkginfo = get_pkginfo(disk_path)
    # Check if the file contains the correct package
    if pkginfo:
        file_pkgname = pkginfo.get("pkgname")

        if file_pkgname != pkg.name:
            return PackageValidationResult(
                status=PackageStatus.WRONG_PACKAGE_IN_FILE,
                message=f"DB entry for {pkg.name!r} points to file containing {file_pkgname!r}",
                pkg_file=Path(pkg.get_local_path()) if pkg.filename else None,
                db_entry_name=pkg.name,
                db_version=pkg.version,
                db_arch=pkg.arch,
                file_version=pkginfo.get("pkgver"),
                file_arch=pkginfo.get("arch"),
            )

    return PackageValidationResult(
        status=PackageStatus.OK,
        message="DB entry is valid",
        pkg_file=Path(pkg.get_local_path()) if pkg.filename else None,
        db_entry_name=pkg.name,
        db_version=pkg.version,
        db_arch=pkg.arch,
    )
