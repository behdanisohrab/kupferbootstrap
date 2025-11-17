import logging
from pathlib import Path

import click

from kupferbootstrap.constants import ARCHES
from kupferbootstrap.distro.distro import get_kupfer_local
from kupferbootstrap.utils import (
    sha256sum as compute_checksum,
)

from ..pkgbuild import discover_pkgbuilds, Pkgbuild
from .common import get_pkginfo


# @cmd_binary.command("prune")
@click.option(
    "--remove-unknown",
    is_flag=True,
    show_default=True,
    help="Delete packages not defined in PKGBUILDs.",
)
@click.option(
    "--remove-outdated",
    is_flag=True,
    show_default=True,
    help="Delete packages whose versions differ from their PKGBUILDs.",
)
@click.option(
    "--remove-untracked/--no-remove-untracked",
    is_flag=True,
    default=True,
    show_default=True,
    help="Delete packages not present in repo DB.",
)
@click.option(
    "--remove-mismatched/--no-remove-mismatched",
    is_flag=True,
    show_default=True,
    help="Delete packages whose checksums differ from DB entries.",
)
@click.option(
    "-n",
    "--noop",
    is_flag=True,
    show_default=True,
    help="Show what would be deleted but don’t remove anything.",
)
@click.option(
    "--noconfirm",
    is_flag=True,
    show_default=True,
    help="Skip confirmation prompt.",
)
@click.option(
    "--strict-pkgbuild-arches",
    is_flag=True,
    help="Strictly validate PKGBUILD specified arches - normally only 'any' vs others are enforced",
)
def cmd_prune_binary_repos(
    remove_unknown: bool,
    remove_untracked: bool,
    remove_mismatched: bool,
    remove_outdated: bool,
    strict_pkgbuild_arches: bool,
    noop: bool,
    noconfirm: bool,
):
    """Clean up binary repos by removing obsolete, untracked, or mismatched packages."""
    to_delete: list[tuple[Path, str]] = []
    pkgbuilds: dict[str, Pkgbuild] | None = None
    for arch in sorted(ARCHES):
        distro = get_kupfer_local(arch=arch, scan=True, in_chroot=False)
        for repo_name, repo_obj in distro.repos.items():

            def _check(pkg_file: Path) -> str | None:
                nonlocal pkgbuilds
                file_repr = f"{arch}/{repo_name}/{pkg_file.name}"
                pkg = next(
                    (
                        p
                        for p in repo_obj.packages.values()
                        if p.filename == pkg_file.name
                    ),
                    None,
                )
                if not pkg:
                    if remove_untracked:
                        return "Package file not found in DB"
                else:
                    if remove_mismatched:
                        db_checksum = compute_checksum(pkg_file)
                        if db_checksum != compute_checksum(pkg_file):
                            return "Checksum mismatches DB"
                if remove_unknown or remove_outdated:
                    pkginfo = get_pkginfo(pkg_file)
                    pkgname = pkginfo["pkgname"]
                    pkgver = pkginfo["pkgver"]
                    assert pkgname and isinstance(pkgname, str)

                    if pkgbuilds is None:
                        pkgbuilds = discover_pkgbuilds()
                    if pkgname not in pkgbuilds:
                        msg = f"{pkgname!r} not found in PKGBUILDs"
                        if remove_unknown:
                            return msg
                        # otherwise there's nothing left to compare
                        logging.warning(f"{file_repr}: {msg}; skipping")
                        return ""
                    pkgbuild = pkgbuilds[pkgname]
                    if pkgbuild.version != pkgver:
                        msg = f"Version differs: binary: {pkgver}, PKGBUILD: {pkgbuild.version}"
                        if remove_outdated:
                            return msg
                        logging.warning(f"{file_repr}: {msg}")
                    if _arch := pkginfo.get("arch"):
                        msg = f"Arches mismatch: binary: {_arch!r}, PKGBUILD: {pkgbuild.arches}"
                        if (_arch == "any") != ("any" in pkgbuild.arches):
                            return msg
                        if _arch not in pkgbuild.arches:
                            if strict_pkgbuild_arches:
                                return msg
                            logging.warning(f"{file_repr}: {msg}; skipping")
                return ""

            base = Path(repo_obj.resolved_url.split("file://")[1])
            files = sorted(base.glob("*.pkg.tar.*"))
            logging.debug(f"Working on {arch}/{repo_name}: {len(files)} files")
            for pkg_file in files:
                reason = _check(pkg_file)
                if reason:
                    logging.debug(
                        f"marking for deletion: {arch}/{repo_name}/{pkg_file.name}: {reason}"
                    )
                    to_delete.append((pkg_file, reason))

    if not to_delete:
        click.echo(
            click.style(
                "Nothing to delete, everything clean! 🎉",
                fg="green",
                bold=True,
            )
        )
        return 0

    click.echo(
        click.style(
            f"\nGathered {len(to_delete)} files for deletion:\n",
            fg="yellow",
            bold=True,
        )
    )
    for pkg_file, reason in to_delete:
        click.echo(
            f"{'/'.join(str(pkg_file).rsplit('/', 3)[-3:])}: "
            + click.style(
                reason,
                fg="yellow",
                bold=True,
            )
        )
    print("")

    if not (noconfirm or noop):
        msg = click.style(
            f"Really delete these {len(to_delete)} files?", fg="red", bold=True
        )
        if not click.confirm(msg):
            logging.info("User aborted.")
            return 1

    for pkg_file, _ in to_delete:
        if noop:
            if pkg_file.exists():
                logging.info(f"Would remove {pkg_file}")
            else:
                logging.warning(
                    f"Wouldn't remove {pkg_file} as it's already missing from disk"
                )
            continue
        pkg_file.unlink(missing_ok=True)

    return 0
