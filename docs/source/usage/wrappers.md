# Wrappers

Kupferbootstrap needs some CLI tools to be available for certain operations.

Most of those are made available through chroots, but there's certain utilities required to bootstrap said chroots.

Kupferbootstrap utilizes a so called **wrapper** for this - it essentially wraps itself in a chroot or similar environment where the required tools are available.

## Wrapper Types

For historical reasons, currently the only available wrapper type is **docker**.

This is currently the default wrapper.

## Disabling

**If your OS is Archlinux or a close derivate and has the following binaries available, you can permanently disable the wrapper in your config:**

- `pacman` (for creating chroots)
- `pacstrap` (for creating chroots; from `arch-install-scripts`)
- `rsync` (for copying chroots)
- `makepkg` (for building packages; from `pacman`)
- `repo-add`/`repo-remove` (for managing local package repos; from `pacman`)
- `losetup` (for building/mounting images; from `util-linux`, not busybox!)

If you have all of these CLI tools available, you can set the wrapper type in your config to `"none"` like so:

```sh
kupferbootstrap config set 'wrapper.type=none'
```


## Future Work

In the future, wrapping into a chroot by autodetecting these tools and having `pacman-static` binaries as a fall-back is planned.
