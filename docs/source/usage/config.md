# Configuration

Kupferbootstrap uses [toml](https://en.wikipedia.org/wiki/TOML) for its configuration file.

The file should usally be managed
via the `kupferbootstrap config`
[`init`](../../cli/kupferbootstrap.config#kupferbootstrap-config-init)
and
[`set`](../../cli/kupferbootstrap.config#kupferbootstrap-config-set)
CLI subcommands.

```{warning}
⚠️ **Important:**  
Do **not** copy example configs from the documentation or other sources as a starting point.  
These examples are **simplified and may be outdated or incomplete**.

Instead, you should **always generate your initial config interactively** using:

[`kupferbootstrap config init`](../../cli/kupferbootstrap.config#kupferbootstrap-config-init)

It will present you with a number of interactive choices.

You might want to read up on [wrappers](#wrappers) before your first run.

Avoid using `config init -N` unless you are very familiar with the configuration values and absolutely need a non-interactive setup.

**You have been warned.**
```

```{hint}
If you already have a working config and only need to create or modify a specific profile, use:

`kupferbootstrap config profile init [optional-profile-name]`
```




## File Location

The configuration is stored in `~/.config/kupfer/kupferbootstrap.toml`, where `~` is your user's home folder.

Kupferbootstrap needs to create a number of folders, e.g. to download `PKGBUILDs.git` and store binary packages.
By default, all of those folders live inside `~/.cache/kupfer/`.

See also the `[paths]` section in your config.

## Sections

A config file is split into sections like so:

```toml
#############################################
# ⚠️ EXAMPLE ONLY — DO NOT COPY THIS CONFIG ⚠️
# Use `kupferbootstrap config init` instead!
#############################################

[pkgbuilds]
git_repo = "https://gitlab.com/kupfer/packages/pkgbuilds.git"
git_branch = "dev"

[pacman]
parallel_downloads = 3
```

Here, we have two sections: `pkgbuilds` and `pacman`.

## Wrappers

**See [the Wrapper documentation](./wrapper)**

You can configure the wrapper type here.

```toml
#############################################
# ⚠️ EXAMPLE ONLY — DO NOT COPY THIS CONFIG ⚠️
# Use `kupferbootstrap config init` instead!
#############################################
[wrapper]
type = "docker"
```

Valid values:
- `"docker"`: Wraps KBS in a docker image of itself
- `"none"`: Disable wrapper. **Please ensure you have the required tools available**.  
  Equivalent to running KBS with `--no-wrapper`

## Flavours

Flavours are preset collections of software and functionality to enable,
i.e. desktop environments like [Gnome](https://en.wikipedia.org/wiki/GNOME)
and [Phosh](https://en.wikipedia.org/wiki/Phosh).

## Profiles

The last section and currently the only one with subsections is the `profiles` section.

A profile is the configuration of a specific device image. It specifies (amongst others):

- the device model
- the flavour (desktop environment)
- the host- and user name
- extra packages to install

Using a profile's `parent` key,
you can inherit settings from another profile.

This allows you to easily keep a number of slight variations of the same target profile around
without the need to constantly modify your Kupferbootstrap configuration file.

```{hint}
Feel free to modify the default profile (`kupferbootstrap config profile set <key>`)
instead of creating child-profiles if you don't need more than one device/flavour/etc.
```

Here's an example:

```{warning}
⚠️ **Do not copy this example directly.**  
Generate your config with `kupferbootstrap config init` instead.  
This example is for reference only.
```

```toml
#############################################
# ⚠️ EXAMPLE ONLY — DO NOT COPY THIS CONFIG ⚠️
# Use `kupferbootstrap config init` or
# `kupferbootstrap config profile init` instead!
#############################################

[profiles]
current = "graphical"

[profiles.default]
parent = ""
device = "sdm845-oneplus-enchilada"
flavour = "barebone"
pkgs_include = [ "wget", "rsync", "nano", "tmux", "zsh", "pv", ]
pkgs_exclude = []
hostname = "kupferphone"
username = "prawn"
size_extra_mb = 800

[profiles.graphical]
parent = "default"
flavour = "phosh"
pkgs_include = [ "firefox", "tilix", "gnome-tweaks" ]
size_extra_mb = "+3000"

[profiles.hades]
parent = "graphical"
flavour = "phosh"
hostname = "hades"

[profiles.recovery]
parent = "default"
flavour = "debug-shell"

[profiles.beryllium]
parent = "graphical"
device = "sdm845-xiaomi-beryllium-ebbg"
flavour = "gnome"
hostname = "pocof1"
```

The `current` key in the `profiles` section controls which profile gets used by Kupferbootstrap by default.

The first subsection (`profiles.default`) describes the `default` profile
which gets created by [`kupferbootstrap config init`](../../cli/kupferbootstrap.config/#kupferbootstrap-config-init).

Next, we have a `graphical` profile that defines a couple of graphical programs for all but the `recovery` profile,
since that doesn't have a GUI.

```{hint}
Feel free to modify the default profile (`kupferbootstrap config profile set <key>`)
instead of creating child-profiles if you don't need more than one device/flavour/etc.
```

### `size_extra_mb`

Note how `size_extra_mb` can either be a plain integer (`800`) or a string,
optionally leading with a plus sign (`+3000`),
which instructs Kupferbootstrap to add the value to the parent profile's `size_extra_mb`.

### `pkgs_include` / `pkgs_exclude`

Like `size_extra_mb`, `pkgs_include` will be merged with the parent profile's `pkgs_include`.

To exclude unwanted packages from being inherited from a parent profile, use `pkgs_exclude` in the child profile.

```{note}
`pkgs_exclude` has no influence on Pacman's dependency resolution.
It only blocks packages during image build that would usually be explicitly installed
due to being listed in a parent profile or the selected flavour.
```
