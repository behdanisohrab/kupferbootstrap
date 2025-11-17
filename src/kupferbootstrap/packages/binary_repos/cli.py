import asyncio
import click
import logging

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from multiprocessing import cpu_count
from pathlib import Path


from kupferbootstrap.constants import ARCHES
from kupferbootstrap.config.state import config
from kupferbootstrap.distro.distro import LocalDistro, get_kupfer_local
from kupferbootstrap.distro.repo import LocalPackage, LocalRepo
from kupferbootstrap.utils import (
    sha256sum as compute_checksum,
)

from ..build import add_file_to_repo, init_prebuilts
from ..pkgbuild import discover_pkgbuilds
from .common import PkginfoParsed, get_pkginfo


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


async def _checksum(f: Path | str) -> str:
    logging.debug(f"Checksumming file {f}")
    return compute_checksum(f)


def _get_pkginfo(pkg_file: Path):
    return get_pkginfo(pkg_file)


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
@click.option(
    "--checksum",
    is_flag=True,
    help="Compare checksums",
)
@click.option(
    "--only-abnormal",
    is_flag=True,
    help="Hide packages that match their DB entry and checksum",
)
@click.option(
    "-j",
    "--threads",
    type=int,
    default=None,
)
def cmd_list_binary_pkgs(
    arch: str | None,
    verbose: bool,
    checksum: bool = False,
    threads: int | None = None,
    only_abnormal: bool = True,
):
    """List packages present in repo directories and check against repo databases."""
    if threads is None:
        threads = config.file.build.threads
    threads = threads or cpu_count()
    logging.debug(f"Running with {threads=}")
    pool = ThreadPoolExecutor(threads)

    def _get_result_msg(
        pkg_file: Path,
        *,
        repo_obj: LocalRepo,
        pkginfos: dict[str, PkginfoParsed],
        files_seen: set[str],
        names_seen: set[str],
    ) -> tuple[str, str] | None:
        files_seen.add(pkg_file.name)
        pkginfo = _get_pkginfo(pkg_file)
        pkginfos[pkg_file.name] = pkginfo
        pkgname = pkginfo["pkgname"]
        assert isinstance(pkgname, str) and pkgname
        names_seen.add(pkgname)
        pkg = repo_obj.packages.get(pkgname)
        repo_name = repo_obj.name
        arch = repo_obj.arch
        if not pkg:
            status = click.style(
                f"Package {pkgname!r} not found in repo DB {arch}/{repo_name}",
                fg="yellow",
                bold=True,
            )
        elif pkg.filename.rsplit("/", 1)[-1] != pkg_file.name:
            _missing = (
                " (which is missing)"
                if not Path(pkg.acquire()).exists()
                else ""
            )
            status = click.style(
                f"Differs from {arch}/{repo_name} repo DB entry "
                f"for {pkgname}: expected {pkg.filename!r}{_missing}",
                fg="yellow",
                bold=True,
            )
        elif checksum:
            assert pkg.filename in files_seen
            assert pkg._desc
            checksum_ok = pkg._desc["SHA256SUM"] == compute_checksum(pkg_file)
            if checksum_ok and only_abnormal:
                return None
            status = (
                click.style("checksums match", fg="green", bold=True)
                if checksum_ok
                else click.style("checksum mismatch", fg="red", bold=True)
            )
            if pkg.version != (pkgver := pkginfo["pkgver"]):
                status += click.style(
                    f"; versions mismatch: file: {pkgver!r}, DB: {pkg.version!r}",
                    fg="red",
                    bold=True,
                )
            if pkg.arch != (pkgarch := pkginfo["arch"]):
                status += click.style(
                    f"; arches mismatch: file: {pkgarch!r}, DB: {pkg.arch!r}",
                    fg="red",
                    bold=True,
                )
        else:
            if only_abnormal:
                return None
            status = click.style("File exists", fg="green", bold=True)
        msg = f"{pkg_file.name}: {status}"
        if verbose and pkg:
            msg += f"  ({pkg.version})"
        return pkg_file.name, msg

    async def scan_repo(
        *,
        repo_name: str,
        repo_obj: LocalRepo,
    ) -> tuple[str, list[str]]:
        loop = asyncio.get_running_loop()
        repo_obj.resolve_url
        base = Path(repo_obj.resolved_url.split("file://")[1])
        files = sorted(base.glob("*.pkg.tar.*"))
        names_seen: set[str] = set()
        files_seen: set[str] = set()
        pkginfos: dict[str, PkginfoParsed] = {}

        logging.info(
            f"Scanning {repo_obj.arch}/{repo_name} ({len(files)} files)"
        )

        def _get_result_threaded(**kwargs):
            return loop.run_in_executor(
                pool, partial(_get_result_msg, **kwargs)
            )

        file_promises = (
            _get_result_threaded(
                pkg_file=pkg_file,
                repo_obj=repo_obj,
                files_seen=files_seen,
                names_seen=names_seen,
                pkginfos=pkginfos,
            )
            for pkg_file in files
        )
        promise = asyncio.gather(*file_promises)
        results: dict[str, str] = dict(t for t in (await promise) if t)

        for pkgname, pkg in repo_obj.packages.items():
            if pkgname in names_seen and pkg.filename in files_seen:
                assert only_abnormal or pkg.filename in results
                continue
            if pkgname not in names_seen:
                if pkg.filename in files_seen:
                    pkginfo = pkginfos[pkg.filename]
                    status = click.style(
                        f"file found but contains wrong package: {pkginfo['pkgname']}",
                        fg="red",
                        bold=True,
                    )
                else:
                    status = click.style(
                        f"no file containing package {pkgname!r} found",
                        fg="yellow",
                        bold=True,
                    )
            else:
                assert pkg.filename not in files_seen
                status = click.style(
                    f"File not found but other files found for package {pkg.name}",
                    fg="red",
                    bold=True,
                )
            if pkg.filename not in results:
                results[pkg.filename] = status
            else:
                logging.warning(
                    f"Skipping duplicate status: exisiting: {results[pkg.filename]!r}; duplicate: {status!r}"
                )
        logging.debug(f"Done parsing {repo_obj.arch}/{repo_obj.name}")
        return repo_name, list(results.values())

    distros: dict[str, LocalDistro] = {}

    async def scan_arch(
        arch: str,
        *,
        distros: dict[str, LocalDistro],
    ) -> tuple[str, dict[str, list[str]]]:
        distro = get_kupfer_local(arch=arch, scan=True, in_chroot=False)
        distros[arch] = distro
        promises = [
            scan_repo(
                repo_name=repo_name,
                repo_obj=repo_obj,
            )
            for repo_name, repo_obj in distro.repos.items()
        ]
        results: dict[str, list[str]] = dict(await asyncio.gather(*promises))
        logging.debug(f"Done parsing {arch=}")
        return arch, results

    async def scan_arches(
        arches: list[str],
        distros: dict[str, LocalDistro] | None = None,
        **kwargs,
    ) -> dict[str, dict[str, list[str]]]:
        distros = {} if distros is None else distros
        arch_futures = [
            scan_arch(arch, distros=distros, **kwargs) for arch in arches
        ]
        return dict(await asyncio.gather(*arch_futures))

    arches = [arch] if arch else sorted(ARCHES)
    results: dict[str, dict[str, list[str]]]

    async def _run():
        return await scan_arches(
            arches=arches,
            distros=distros,
        )

    loop = asyncio.get_event_loop()
    results = loop.run_until_complete(_run())

    content_shown = False
    for arch in arches:
        arch_results = results[arch]
        distro = distros[arch]
        for repo_name, msgs in arch_results.items():
            if only_abnormal and not msgs:
                continue
            repo_obj = distro.repos[repo_name]
            base = Path(repo_obj.resolved_url.split("file://")[1])
            click.echo(
                click.style(
                    f"\n{arch}/{repo_name}: {base}\n",
                    fg="magenta",
                )
            )
            for msg in msgs:
                content_shown = True
                click.echo(msg)

    if not content_shown:
        click.echo(
            click.style("\nNo packages to display", fg="yellow", bold=True)
        )

    return 0
