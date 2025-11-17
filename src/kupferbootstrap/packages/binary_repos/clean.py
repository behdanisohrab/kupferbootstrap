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
def cmd_prune_binary_repos(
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
