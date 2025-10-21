import logging
import os
import pwd
import subprocess

from subprocess import (
    CompletedProcess,
)  # make it easy for users of this module
from shlex import quote as shell_quote
from typing import IO, Literal, overload, Optional, Union

from kupferbootstrap.typehelpers import TypeAlias

ElevationMethod: TypeAlias = str

FileDescriptor: TypeAlias = Union[int, IO]

# as long as **only** sudo is supported, hardcode the default into ELEVATION_METHOD_DEFAULT.
# when other methods are added, all mentions of ELEVATION_METHOD_DEFAULT should be replaced by a config key.

ELEVATION_METHOD_DEFAULT = "sudo"

ELEVATION_METHODS: dict[ElevationMethod, list[str]] = {
    "none": [],
    "sudo": ["sudo", "--"],
}


def generate_env_cmd(env: dict[str, str]):
    return ["/usr/bin/env"] + [f"{key}={value}" for key, value in env.items()]


def flatten_shell_script(
    script: Union[list[str], str],
    shell_quote_items: bool = False,
    wrap_in_shell_quote=False,
) -> str:
    """
    takes a shell-script and returns a flattened string for consumption with `sh -c`.

    `shell_quote_items` should only be used on `script` arrays that have no shell magic anymore,
    e.g. `['bash', '-c', 'echo $USER']`, which would return the string `'bash' '-c' 'echo user'`,
    which is suited for consumption by another bash -c process.
    """
    if not isinstance(script, str) and isinstance(script, list):
        cmds = script
        if shell_quote_items:
            cmds = [shell_quote(i) for i in cmds]
        else:
            cmds = [(i if i != "" else '""') for i in cmds]
        script = " ".join(cmds)
    if wrap_in_shell_quote:
        script = shell_quote(script)
    return script


def wrap_in_bash(
    cmd: Union[list[str], str], flatten_result=True
) -> Union[str, list[str]]:
    res: Union[str, list[str]] = [
        "/bin/bash",
        "-c",
        flatten_shell_script(
            cmd, shell_quote_items=False, wrap_in_shell_quote=False
        ),
    ]
    if flatten_result:
        res = flatten_shell_script(
            res, shell_quote_items=True, wrap_in_shell_quote=False
        )
    return res


def generate_cmd_elevated(
    cmd: Union[list[str], str], elevation_method: ElevationMethod
):
    "wraps `cmd` in the necessary commands to escalate, e.g. `['sudo', '--', cmd]`."
    if isinstance(cmd, str):
        cmd = wrap_in_bash(cmd, flatten_result=False)
        assert not isinstance(cmd, str)  # typhints cmd as list[str]
    if elevation_method not in ELEVATION_METHODS:
        raise Exception(f"Unknown elevation method {elevation_method}")
    return ELEVATION_METHODS[elevation_method] + cmd


def generate_cmd_su(
    cmd: Union[list[str], str],
    switch_user: str,
    elevation_method: Optional[ElevationMethod] = None,
    force_su: bool = False,
    force_elevate: bool = False,
):
    """
    returns cmd to escalate (e.g. sudo) and switch users (su) to run `cmd` as `switch_user` as necessary.
    If `switch_user` is neither the current user nor root, cmd will have to be flattened into a single string.
    A result might look like `['sudo', '--', 'su', '-s', '/bin/bash', '-c', cmd_as_a_string]`.
    """
    current_uid = os.getuid()
    if pwd.getpwuid(current_uid).pw_name != switch_user or force_su:
        if switch_user != "root" or force_su:
            cmd = [
                "/bin/su",
                switch_user,
                "-s",
                "/bin/bash",
                "-c",
                flatten_shell_script(cmd, shell_quote_items=True),
            ]
        if (
            current_uid != 0 or force_elevate
        ):  # in order to use `/bin/su`, we have to be root first.
            cmd = generate_cmd_elevated(
                cmd, elevation_method or ELEVATION_METHOD_DEFAULT
            )

    return cmd


@overload
def run_cmd(
    script: Union[str, list[str]],
    *,
    attach_tty: Literal[True],
    env: dict[str, str] = {},
    capture_output: bool = False,
    cwd: Optional[str] = None,
    switch_user: Optional[str] = None,
    elevation_method: Optional[ElevationMethod] = None,
    stdout: Optional[FileDescriptor] = None,
    stderr: Optional[FileDescriptor] = None,
) -> int: ...


@overload
def run_cmd(
    script: Union[str, list[str]],
    *,
    env: dict[str, str] = {},
    attach_tty: Literal[False] = False,
    capture_output: bool = False,
    cwd: Optional[str] = None,
    switch_user: Optional[str] = None,
    elevation_method: Optional[ElevationMethod] = None,
    stdout: Optional[FileDescriptor] = None,
    stderr: Optional[FileDescriptor] = None,
) -> CompletedProcess: ...


def run_cmd(
    script: Union[str, list[str]],
    *,
    env: dict[str, str] = {},
    attach_tty: bool = False,
    capture_output: bool = False,
    cwd: Optional[str] = None,
    switch_user: Optional[str] = None,
    elevation_method: Optional[ElevationMethod] = None,
    stdout: Optional[FileDescriptor] = None,
    stderr: Optional[FileDescriptor] = None,
) -> Union[CompletedProcess, int]:
    "execute `script` as `switch_user`, elevating and su'ing as necessary"
    kwargs: dict = {}
    env_cmd = []
    if env:
        env_cmd = generate_env_cmd(env)
        kwargs["env"] = env
    if not attach_tty:
        if (stdout, stderr) == (None, None):
            kwargs["capture_output"] = capture_output
        else:
            for name, fd in {"stdout": stdout, "stderr": stderr}.items():
                if fd is not None:
                    kwargs[name] = fd
    script = flatten_shell_script(script)
    if cwd:
        kwargs["cwd"] = cwd
    wrapped_script: list[str] = wrap_in_bash(script, flatten_result=False)  # type: ignore
    cmd = env_cmd + wrapped_script
    if switch_user:
        cmd = generate_cmd_su(
            cmd, switch_user, elevation_method=elevation_method
        )
    logging.debug(
        f'Running cmd: "{cmd}"' + (f" (path: {repr(cwd)})" if cwd else "")
    )
    if attach_tty:
        return subprocess.call(cmd, **kwargs)
    else:
        return subprocess.run(cmd, **kwargs)


def run_root_cmd(*kargs, **kwargs):
    kwargs["switch_user"] = "root"
    return run_cmd(*kargs, **kwargs)


def elevation_noop(**kwargs):
    run_root_cmd("/bin/true", **kwargs)
