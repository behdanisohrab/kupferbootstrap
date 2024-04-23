import logging
import os
import sys

from glob import glob
from shutil import rmtree
from typing import ClassVar

from constants import Arch
from exec.cmd import run_root_cmd
from exec.file import makedir, root_makedir
from config.state import config

from .abstract import Chroot, get_chroot
from .helpers import base_chroot_name


class BaseChroot(Chroot):

    _copy_base: ClassVar[bool] = False

    def create_rootfs(self, reset, pacman_conf_target, active_previously):
        if reset:
            logging.info(f'Resetting {self.name}')
            for dir in glob(os.path.join(self.path, '*')):
                rmtree(dir)
        makedir(config.get_path('chroots'))
        root_makedir(self.get_path())

        self.write_pacman_conf()
        self.mount_pacman_cache()

        logging.info(f'Pacstrapping chroot {self.name}: {", ".join(self.base_packages)}')

        result = run_root_cmd(
            [
                'pacstrap',
                '-C',
                pacman_conf_target,
                '-G',
                self.path,
                *self.base_packages,
                '--needed',
                '--overwrite=*',
                '-yyuu',
            ],
            stderr=sys.stdout,
        )
        if result.returncode != 0:
            raise Exception(f'Failed to initialize chroot "{self.name}"')

        # This indicator is used to prevent boot-deploy from flashing aboot.img after creation
        logging.info('Creating chroot indicator file')

        result = run_root_cmd(
            [
                'touch',
                f'{self.path}/in-kupferbootstrap',
            ],
            stderr=sys.stdout,
        )
        if result.returncode != 0:
            raise Exception('Failed to create chroot indicator file')
        self.initialized = True


def get_base_chroot(arch: Arch) -> BaseChroot:
    name = base_chroot_name(arch)
    args = dict(arch=arch, copy_base=False)
    chroot = get_chroot(name, initialize=False, chroot_class=BaseChroot, chroot_args=args)
    assert isinstance(chroot, BaseChroot)
    return chroot
