import logging
from pathlib import Path
from typing import Iterable, TypeAlias

import click

from kupferbootstrap.constants import ARCHES
from kupferbootstrap.distro.distro import get_kupfer_local
from kupferbootstrap.distro.repo import LocalPackage, LocalRepo
from kupferbootstrap.utils import (
    sha256sum as compute_checksum,
    read_files_from_tar,
)

from ..build import add_file_to_repo, init_prebuilts
from ..pkgbuild import discover_pkgbuilds, Pkgbuild

PkginfoParsed: TypeAlias = dict[str, str | list[str]]


def parse_pkginfo(pkginfo_txt: str, filename: str) -> PkginfoParsed:
    assert isinstance(pkginfo_txt, str), "parser input must be string"
    pkginfo: dict[str, str | list[str]] = {}
    sep = " = "
    for line in pkginfo_txt.strip().splitlines(keepends=False):
        line = line.strip()
        if line.startswith("#"):
            continue
        if sep not in line:
            logging.warning(f"{filename}: ignoring unparsable line {line!r}")
            continue
        val: str | list[str]
        key, val = line.split(sep, 1)
        if key in pkginfo:
            current = pkginfo[key]
            if not isinstance(current, list):
                val = [current, val]
            else:
                val = [*current, val]
        pkginfo[key] = val
    return pkginfo


def get_pkginfo(pkg_file: Path) -> PkginfoParsed:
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


@click.group("binary")
def cmd_binary():
    """Manage local binary repositories (prebuilt packages)."""


@cmd_binary.command("init")
@click.option(
    "--arch",
    type=click.Choice(ARCHES),
    help="Restrict to a specific architecture (default: all).",
)
def cmd_init_binary_repos(arch: str | None = None):
    """Initialise local binary repositories and ensure directory structure exists."""

    arches = [arch] if arch else ARCHES
    for a in arches:
        logging.info(f"Initialising binary repo for {a}")
        init_prebuilts(a)
    return 0


@cmd_binary.command("ingest")
@click.argument(
    "packages",
    nargs=-1,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option("--repo", help="Target repository (autodetected if omitted).")
@click.option(
    "--arch",
    type=click.Choice(ARCHES),
    help="Restrict target architecture.",
)
@click.option(
    "--allow-unknown-pkgs",
    is_flag=True,
    show_default=True,
    default=False,
    help="Allow packages not in PKGBUILDs.",
)
@click.option(
    "--allow-wrong-repo",
    is_flag=True,
    show_default=True,
    default=False,
    help="Allow adding known packages to the wrong repo.",
)
@click.option(
    "--allow-wrong-arch",
    is_flag=True,
    show_default=True,
    default=False,
    help="""
    Allow adding known packages to the wrong architecture.\n

    By default, the PKGBUILD's _arches=(all|specific) hint is respected.

    If this flag is given, all architectures are valid, even a mismatch of "any" and concrete architectures between binary and PKGBUILD.
    """,
)
@click.option(
    "--remove-original",
    is_flag=True,
    show_default=True,
    default=False,
    help="Remove the original files after copying to repo",
)
@click.option(
    "-n",
    "--noop",
    is_flag=True,
    help="Show actions but don’t modify anything.",
)
def cmd_ingest_binary_pkgs(
    packages: list[Path],
    repo: str | None,
    arch: str | None,
    allow_unknown_pkgs: bool,
    allow_wrong_repo: bool,
    allow_wrong_arch: bool,
    noop: bool,
    remove_original: bool,
):
    """Manueally add binary packages (.pkg.tar.*) to the appropriate binary repository.

    **USUALLY YOU SHOULD BE USING `packages build` TO BUILD PKGS FROM PKGBUILDS AND ADD THEM TO THE REPOS AUTOMATICALLY!**
    """
    if not packages:
        raise click.UsageError("No package files specified.")

    pkgbuilds = discover_pkgbuilds(lazy=True)

    if arch == "any":
        raise click.UsageError("--arch=any is not allowed")

    todo: list[tuple[Path, str, str, bool]] = []
    _default_arch = sorted(ARCHES)[0]

    for pkg_path in packages:
        parsed = get_pkginfo(pkg_path)
        target_repo: str | None
        assert isinstance(parsed["arch"], str)
        target_arch: str = parsed["arch"]
        if target_arch not in [*ARCHES, "any"]:
            raise Exception(f"Unknown arch {target_arch!r}")
        if (pkgname := parsed["pkgname"]) not in pkgbuilds:
            if arch and (target_arch not in [arch, "any"]):
                raise Exception(
                    f"{pkg_path.name} has wrong arch: "
                    f"{target_arch}; expected: {[arch, 'any']}"
                )
            msg = f"{pkg_path.name}: {pkgname} not in PKGBUILDs"
            if not allow_unknown_pkgs:
                raise Exception(msg)
            if not repo:
                raise Exception(
                    f"Can't detect repo for unknown pkg {pkg_path.name} without a PKGBUILD.\n"
                    "You probably forgot to specify --repo"
                )
            target_repo = repo
            logging.warning(msg)
        else:
            assert isinstance(pkgname, str)
            pkgbuild = pkgbuilds[pkgname]
            target_repo = repo or pkgbuild.repo
            if target_arch not in pkgbuild.arches:
                msg = (
                    f"{pkg_path.name} has unexpected architecture: binary: "
                    f"{target_arch!r}, PKGBUILD: {pkgbuild.arches}"
                )
                conditions = [
                    target_arch != "any",
                    "any" not in pkgbuild.arches,
                    pkgbuild.arches_hint == "all",
                ]
                if all(conditions):
                    logging.info(
                        f"Allowing extra arch {target_arch!r} for {pkg_path.name} "
                        "since its PKGBUILD specifies _arches=all.\n"
                        "Consider extending the PKGBUILD's arch=() array."
                    )
                else:
                    if not allow_wrong_arch:
                        raise Exception(msg)
                    logging.warning(msg)
            if (pkgver := parsed["pkgver"]) != pkgbuild.version:
                logging.warning(
                    f"Versions differ: binary: {pkgver!r}, PKGBUILD: {pkgbuild.version}"
                )
        target_arch_orig = target_arch
        if target_arch == "any":
            target_arch = _default_arch
        distro = get_kupfer_local(arch=target_arch, scan=True, in_chroot=False)
        if target_repo not in distro.repos:
            raise click.BadParameter(f"Unknown repo {repo!r}")
        if target_arch_orig == "any":
            items = [
                (
                    pkg_path,
                    _arch,
                    target_repo,
                    # remove the first item if requested (this list will be reversed later -> removal will be last)
                    bool(remove_original and i == 0),
                )
                for i, _arch in enumerate(sorted(ARCHES, reverse=True))
            ]
            todo.extend(reversed(items))
            continue
        todo.append((pkg_path, target_arch, target_repo, remove_original))

    if not todo:
        raise Exception("No pkgs to ingest?!")
    for pkg_path, target_arch, target_repo, rm in todo:
        if noop:
            logging.info(
                f"Would copy {pkg_path} -> {target_arch}/{target_repo}/{pkg_path.name}"
            )
            continue
        add_file_to_repo(
            str(pkg_path),
            arch=target_arch,
            repo_name=target_repo,
            remove_original=rm,
        )
        logging.info(f"Ingested {pkg_path} to {target_arch}/{target_repo}")
    return 0


@cmd_binary.command("remove")
@click.argument("packages", nargs=-1)
@click.option(
    "--arch",
    type=click.Choice(ARCHES + ["all"]),
    multiple=True,
    help="Restrict to certain architectures.",
    default=["all"],
)
@click.option(
    "--repo", type=str, multiple=True, help="Restrict to certain repositories."
)
@click.option(
    "--ignore-not-found",
    is_flag=True,
    help="Suppress errors for missing packages.",
)
@click.option(
    "--delete-files / --no-delete-files",
    help="Whether to also delete the pkg files or only drop them from the repo DB",
    show_default=True,
    default=True,
)
@click.option(
    "-n",
    "--noop",
    is_flag=True,
    help="Show what would be removed but don’t delete anything.",
)
@click.option(
    "--noconfirm",
    is_flag=True,
    show_default=True,
    help="Skip confirmation prompt.",
)
def cmd_remove_binary_pkgs(
    packages: list[str],
    arch: list[str] | None,
    repo: list[str],
    ignore_not_found: bool,
    delete_files: bool,
    noop: bool,
    noconfirm: bool,
) -> int:
    """Remove packages from local binary repositories."""
    if not packages:
        raise click.UsageError("No package names provided.")

    packages = sorted(set(packages))
    if arch and "all" in arch:
        logging.debug(f"Using all arches: {ARCHES}")
        arch = ARCHES
    arches = set(list(arch or []) or ARCHES)
    found: set[str] = set()
    to_drop: dict[LocalRepo, list[LocalPackage]] = {}
    for a in sorted(arches):
        distro = get_kupfer_local(arch=a, scan=True, in_chroot=False)
        for repo_name, repo_obj in distro.repos.items():
            if repo and repo_name not in repo:
                continue
            for name in packages:
                if name not in repo_obj.packages:
                    logging.debug(f"Pkg {name!r} not found in {a}/{repo_name}")
                    continue
                found.add(name)
                pkg = repo_obj.packages[name]
                logging.debug(
                    f"Marking for DB drop: {a}/{repo_name}/{name}: {pkg.filename}"
                )
                to_drop.setdefault(repo_obj, [])
                to_drop[repo_obj].append(pkg)
                del pkg
    assert found.issubset(packages)
    if missing := sorted(set(packages) - found):
        msg = f"some packages were not found: {missing}"
        if not ignore_not_found:
            raise Exception(f"Error: {msg}")
        logging.warning(msg)

    # sort results
    to_drop = dict(
        sorted(to_drop.items(), key=lambda t: f"{t[0].arch}/{t[0].name}")
    )

    for repo_obj, pkgs in to_drop.items():
        assert pkgs
        verb = "Will" if not noop else "Would"
        msg = click.style(
            f"\n{verb} drop {len(pkgs)} pkgs from %s:\n", fg="blue", bold=True
        ) % click.style(
            f"{repo_obj.arch}/{repo_obj.name}",
            fg="green",
            bold=True,
            reset=True,
        )
        msg += "\n".join(f"  - {pkg.name}: {pkg.version}" for pkg in pkgs)
        click.echo(
            msg,
        )

    if noop:
        return 0

    if not noconfirm:
        pkg_count = sum(len(li) for li in to_drop.values())
        msg = click.style(
            f"Really drop these {pkg_count} packages?",
            fg="red",
            bold=True,
        )
        if not click.confirm(msg):
            logging.info("User aborted.")
            return 1

    for repo_obj, pkgs in to_drop.items():
        repo_obj.remove_package(
            [p.name for p in pkgs],
            delete_files=delete_files,
            prune_pacman_cache=delete_files,
            allow_missing=False,
        )

    return 0


@cmd_binary.command("list")
@click.option(
    "--arch", type=click.Choice(ARCHES), help="Filter by architecture."
)
@click.option(
    "-v",
    "--verbose",
    is_flag=True,
    help="Show version and checksum information.",
)
def cmd_list_binary_pkgs(
    arch: str | None,
    verbose: bool,
):
    """List packages present in repo directories and check against repo databases."""
    arches = [arch] if arch else sorted(ARCHES)
    for a in arches:
        distro = get_kupfer_local(arch=a, scan=True, in_chroot=False)
        for repo_name, repo_obj in distro.repos.items():
            base = Path(repo_obj.resolved_url.split("file://")[1])
            click.echo(
                click.style(
                    f"\n{a}/{repo_name}: {base}\n",
                    fg="magenta",
                )
            )
            files = sorted(base.glob("*.pkg.tar.*"))
            for pkg_file in files:
                pkg = next(
                    (
                        p
                        for p in repo_obj.packages.values()
                        if p.filename == pkg_file.name
                    ),
                    None,
                )
                if not pkg:
                    status = click.style("not in DB", fg="yellow", bold=True)
                else:
                    checksum_ok = compute_checksum(
                        pkg_file
                    ) == compute_checksum(pkg_file)
                    status = (
                        click.style("ok", fg="green", bold=True)
                        if checksum_ok
                        else click.style(
                            "checksum mismatch", fg="red", bold=True
                        )
                    )
                msg = f"{pkg_file.name}: {status}"
                if verbose and pkg:
                    msg += f"  ({pkg.version})"
                click.echo(msg)
    return 0


@cmd_binary.command("prune")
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
