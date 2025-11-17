import logging
from pathlib import Path

import asyncio
import click

from kupferbootstrap.constants import ARCHES
from kupferbootstrap.distro.distro import get_kupfer_local
from kupferbootstrap.distro.repo import LocalRepo

from ..pkgbuild import discover_pkgbuilds, Pkgbuild
from .common import (
    get_thread_pool_executor,
    validate_db_entry,
    validate_package_file,
    PackageStatus,
)


@click.group("prune")
def cmd_prune():
    """
    Prune orphaned binary package files or repo DB entries
    """


@cmd_prune.command("files")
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
    help="Show what would be deleted but don't remove anything.",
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
@click.option(
    "-j",
    "--threads",
    default=0,
    help="Run in parallel. Pass 0 to use number of logical cores.",
)
@click.option(
    "-a",
    "--arch",
    "arches",
    multiple=True,
    default=ARCHES,
    help="Restrict to one or more architectures",
)
@click.option(
    "-r",
    "--repo",
    "repos",
    multiple=True,
    default=None,
    help="Restrict to one or more repositories",
)
def cmd_prune_binary_files(
    remove_unknown: bool,
    remove_outdated: bool,
    remove_mismatched: bool,
    remove_untracked: bool,
    strict_pkgbuild_arches: bool,
    noop: bool,
    noconfirm: bool,
    threads: int = 0,
    arches: list[str] | None = None,
    repos: list[str] | None = None,
):
    """Clean up binary repos by removing obsolete, untracked, or mismatched packages."""
    to_delete: list[tuple[Path, str]] = []
    pkgbuilds: dict[str, Pkgbuild] | None = None

    pool = get_thread_pool_executor(threads)

    if remove_unknown or remove_outdated:
        pkgbuilds = discover_pkgbuilds()

    arches = sorted(set(arches or ARCHES))

    async def _check_repo(
        arch: str,
        repo_obj: LocalRepo,
    ) -> tuple[str, dict[Path, str | None]]:
        repo_name = repo_obj.name

        def _check(pkg_file: Path) -> str | None:
            file_repr = f"{arch}/{repo_name}/{pkg_file.name}"

            # Validate the package file
            result = validate_package_file(
                pkg_file=pkg_file,
                repo_obj=repo_obj,
                check_checksum=remove_mismatched,
                pkgbuilds=pkgbuilds,
                strict_pkgbuild_arches=strict_pkgbuild_arches,
            )
            if pkg_file.name.startswith("initsquared"):
                logging.debug(f"Got {result=}")
            # Determine if we should delete based on status and flags
            if result.status == PackageStatus.NOT_IN_DB and remove_untracked:
                return "Package file not found in DB"

            if (
                result.status == PackageStatus.CHECKSUM_MISMATCH
                and remove_mismatched
            ):
                return result.message

            if (
                result.status == PackageStatus.NOT_IN_PKGBUILD
                and remove_unknown
            ):
                return result.message

            if result.status == PackageStatus.VERSION_MISMATCH:
                if remove_outdated:
                    return result.message
                else:
                    logging.warning(f"{file_repr}: {result.message}; skipping")

            if result.status == PackageStatus.ARCH_MISMATCH:
                if strict_pkgbuild_arches:
                    return result.message
                else:
                    logging.warning(f"{file_repr}: {result.message}; skipping")

            # Log warnings for issues we're not acting on
            if (
                result.status != PackageStatus.NOT_IN_DB
            ) and result.is_abnormal:
                if (
                    result.status == PackageStatus.NOT_IN_PKGBUILD
                    and not remove_unknown
                ):
                    logging.warning(f"{file_repr}: {result.message}; skipping")

            return None

        def _check_and_log(pkg_file: Path) -> tuple[Path, str | None]:
            reason = _check(pkg_file)
            if reason:
                to_delete.append((pkg_file, reason))
            return pkg_file, reason

        base = Path(repo_obj.resolved_url.split("file://")[1])
        files = sorted(base.glob("*.pkg.tar.*"))

        async def _run_check_loop() -> list[tuple[Path, str | None]]:
            loop = asyncio.get_running_loop()
            promise = asyncio.gather(
                *(
                    loop.run_in_executor(pool, _check_and_log, pkg_file)
                    for pkg_file in files
                )
            )
            logging.info(f"Working on {arch}/{repo_name}: {len(files)} files")
            return list(await promise)

        reasons = await _run_check_loop()
        return repo_name, dict(reasons)

    async def _check_arch(
        arch: str,
    ) -> tuple[str, dict[str, dict[Path, str | None]]]:
        distro = get_kupfer_local(arch=arch, scan=True, in_chroot=False)
        data = await asyncio.gather(
            *(
                _check_repo(arch, repo)
                for repo in distro.repos.values()
                if (not repos) or repo.name in repos
            )
        )
        return arch, dict(data)

    async def _check_arches() -> dict[str, dict[str, dict[Path, str | None]]]:
        return dict(
            await asyncio.gather(*(_check_arch(arch) for arch in arches))
        )

    results: dict[str, dict[str, dict[Path, str | None]]] = asyncio.run(
        _check_arches()
    )
    for arch in results:
        for repo_name, reasons in results[arch].items():
            for pkg_file, reason in reasons.items():
                if reason:
                    logging.debug(
                        f"marking for deletion: {arch}/{repo_name}/{pkg_file.name}: {reason}"
                    )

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


@cmd_prune.command("db")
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
    "--remove-missing",
    is_flag=True,
    show_default=True,
    default=True,
    help="Remove DB entries for files that don't exist on disk.",
)
@click.option(
    "--remove-wrong-package",
    is_flag=True,
    show_default=True,
    help="Remove DB entries pointing to files containing different packages.",
)
@click.option(
    "-n",
    "--noop",
    is_flag=True,
    show_default=True,
    help="Show what would be removed but don't modify DB.",
)
@click.option(
    "--noconfirm",
    is_flag=True,
    show_default=True,
    help="Skip confirmation prompt.",
)
@click.option(
    "--remove-files",
    is_flag=True,
    show_default=True,
    default=False,
    help="Delete associated files along with their DB entries if existing",
)
@click.option(
    "-j",
    "--threads",
    default=0,
    help="Run in parallel. Pass 0 to use number of logical cores.",
)
@click.option(
    "-a",
    "--arch",
    "arches",
    multiple=True,
    default=ARCHES,
    help="Restrict to one or more architectures",
)
@click.option(
    "-r",
    "--repo",
    "repos",
    multiple=True,
    default=None,
    help="Restrict to one or more repositories",
)
def cmd_prune_db_entries(
    remove_unknown: bool,
    remove_outdated: bool,
    remove_missing: bool,
    remove_wrong_package: bool,
    remove_files: bool,
    noop: bool,
    noconfirm: bool,
    threads: int = 0,
    arches: list[str] = ARCHES,
    repos: list[str] | None = None,
):
    """Clean up repo databases by removing entries for missing or mismatched files."""
    from kupferbootstrap.distro.repo import LocalRepo, LocalPackage

    pool = get_thread_pool_executor(threads)

    # Structure: {repo_obj: [(pkg, reason), ...]}
    to_remove: dict[LocalRepo, list[tuple[LocalPackage, str]]] = {}
    repo_cache: dict[str, dict[str, LocalRepo]] = {}

    def check_pkg(
        pkg: LocalPackage, repo_obj: LocalRepo
    ) -> tuple[LocalPackage, str] | None:
        pkgname = pkg.name
        result = validate_db_entry(
            pkg=pkg,
            repo_obj=repo_obj,
        )
        repo_name = repo_obj.name
        arch = repo_obj.arch
        should_remove = False
        reason = ""

        if result.status == PackageStatus.FILE_MISSING and remove_missing:
            should_remove = True
            reason = result.message
        elif (
            result.status == PackageStatus.WRONG_PACKAGE_IN_FILE
            and remove_wrong_package
        ):
            should_remove = True
            reason = result.message

        if should_remove:
            logging.debug(
                f"marking for DB removal: {arch}/{repo_name}/{pkgname}: {reason}"
            )
            return pkg, reason
        elif result.is_abnormal:
            logging.warning(
                f"Ignoring: {arch}/{repo_name}/{pkgname}: {result.status} {reason}"
            )
        return None

    async def check_repo(
        repo_obj: LocalRepo,
    ) -> tuple[str, dict[LocalPackage, str]]:
        repo_name = repo_obj.name
        repo_cache[repo_obj.arch][repo_name] = repo_obj

        # pkginfos = asyncio.run(_gather_pkginfos(files))
        loop = asyncio.get_running_loop()
        logging.info(
            f"Checking {repo_obj.arch}/{repo_name} ({len(repo_obj.packages)} packages)"
        )
        # Check each DB entry
        promises = (
            loop.run_in_executor(pool, check_pkg, pkg, repo_obj)
            for pkg in repo_obj.packages.values()
        )
        return repo_name, dict(t for t in await asyncio.gather(*promises) if t)

    async def check_arch(
        arch: str,
    ) -> tuple[str, dict[str, dict[LocalPackage, str]]]:
        repo_cache[arch] = {}
        distro = get_kupfer_local(arch=arch, scan=True, in_chroot=False)
        promises = (
            check_repo(repo_obj)
            for repo_name, repo_obj in distro.repos.items()
            if (not repos) or repo_name in repos
        )
        return arch, dict(await asyncio.gather(*promises))

    async def check_arches(
        arches: list[str],
    ) -> dict[str, dict[str, dict[LocalPackage, str]]]:
        return dict(
            await asyncio.gather(*(check_arch(arch) for arch in arches))
        )

    arches = sorted(set(arches or ARCHES))
    results: dict[str, dict[str, dict[LocalPackage, str]]] = asyncio.run(
        check_arches(arches)
    )
    for arch in results:
        for repo_name, repo_issues in results[arch].items():
            repo_obj = repo_cache[arch][repo_name]
            if repo_issues:
                to_remove[repo_obj] = []
            for pkg, reason in repo_issues.items():
                to_remove[repo_obj].append((pkg, reason))

    if not to_remove:
        click.echo(
            click.style(
                "Nothing to remove, all DB entries valid! 🎉",
                fg="green",
                bold=True,
            )
        )
        return 0

    # Display what will be removed
    total_count = sum(len(pkgs) for pkgs in to_remove.values())
    click.echo(
        click.style(
            f"\nGathered {total_count} DB entries for removal:\n",
            fg="yellow",
            bold=True,
        )
    )

    for repo_obj, entries in sorted(
        to_remove.items(), key=lambda x: f"{x[0].arch}/{x[0].name}"
    ):
        click.echo(
            click.style(
                f"\n{repo_obj.arch}/{repo_obj.name}:",
                fg="magenta",
                bold=True,
            )
        )
        for pkg, reason in entries:
            click.echo(
                f"  {pkg.name} ({pkg.version}): "
                + click.style(reason, fg="yellow")
            )

    print("")

    if not (noconfirm or noop):
        msg = click.style(
            f"Really remove these {total_count} DB entries?",
            fg="red",
            bold=True,
        )
        if not click.confirm(msg):
            logging.info("User aborted.")
            return 1

    # Perform removal
    for repo_obj, entries in to_remove.items():
        pkg_names = [pkg.name for pkg, _ in entries]

        if noop:
            logging.info(
                f"Would remove {len(pkg_names)} entries from "
                f"{repo_obj.arch}/{repo_obj.name}: {', '.join(pkg_names)}"
            )
            continue

        # Remove from DB without deleting files
        repo_obj.remove_package(
            pkg_names,
            delete_files=False,
            prune_pacman_cache=False,
            allow_missing=True,
        )

        logging.info(
            f"Removed {len(pkg_names)} entries from {repo_obj.arch}/{repo_obj.name}"
        )

    return 0
