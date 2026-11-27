# php-dev-shell

A generic, reusable [Nix flake](https://nixos.wiki/wiki/Flakes) input providing a PHP

+ Composer dev shell, meant to be consumed by any PHP project via its own `flake.nix`.

The point of centralizing this in one repository is that a change made here — say, tweaking a default `php.ini`
setting — can be pulled into every consumer project with a single `nix flake update php-dev-shell`, instead
of editing each project's `flake.nix` by hand.

No PHP version, extension, or package is imposed by default: everything is provided by the consuming project through
`lib.mkDevShell`.

This repository is also the **single source of truth for the `nixpkgs` revision**: consumers do not pin their own
(see [One nixpkgs pin for everyone](#one-nixpkgs-pin-for-everyone)).

## Usage

Minimal example — just pick a PHP version:

```nix
{
  description = "my-project dev shell (PHP 8.4)";

  inputs = {
    php-dev-shell.url = "github:DjLeChuck/php-dev-shell";
    # No nixpkgs URL of its own: the revision is the one pinned by php-dev-shell.
    nixpkgs.follows = "php-dev-shell/nixpkgs";
  };

  outputs =
    { nixpkgs, php-dev-shell, ... }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "x86_64-darwin"
        "aarch64-darwin"
      ];
      forEachSystem = f: nixpkgs.lib.genAttrs systems f;
    in
    {
      devShells = forEachSystem (
        system:
        let
          pkgs = import nixpkgs { inherit system; };
        in
        {
          default = php-dev-shell.lib.mkDevShell {
            inherit pkgs;
            php = pkgs.php84;
          };
        }
      );
    };
}
```

`nixpkgs.follows = "php-dev-shell/nixpkgs"` should always be kept, and `php-dev-shell` must **not** get an
`inputs.nixpkgs.follows` of its own: that is what keeps a single `nixpkgs` in the consumer's `flake.lock`, shared
with every other project built the same way.

Advanced example, using every extension point:

```nix
default = php-dev-shell.lib.mkDevShell {
  inherit pkgs;
  php = pkgs.php83;

  extraPhpExtensions = all: with all; [
    amqp
    curl
    intl
    mbstring
    pdo_pgsql
    pgsql
  ];

  # Full override of the default ini block (date.timezone/memory_limit), since
  # extraPhpIni replaces rather than merges with the default.
  extraPhpIni = ''
    date.timezone = Europe/Paris
    memory_limit = 512M
    opcache.enable = 1
    opcache.enable_cli = 0
  '';

  # `.out` rather than `.dev`: avoids ~540MB of unneeded LLVM/clang closure for
  # a simple postgres client in a dev shell.
  extraPackages = [
    pkgs.postgresql_16.out
    pkgs.dart-sass
  ];

  extraEnv = {
    SASS_BINARY = "${pkgs.dart-sass}/bin/sass";
  };

  extraShellHook = ''
    export PGDATA="$PWD/var/postgres/data"
    export DATABASE_URL="postgresql://user@127.0.0.1:5488/mydb?serverVersion=16&charset=utf8"
  '';
};
```

## Project-root `php.ini` override

Mimicking [Symfony CLI](https://symfony.com/doc/current/setup/symfony_server.html)'s behavior: if the
consumer project has its own `php.ini` at the root of its repository, it is automatically merged on top
of the shell's `php.ini` (built from `extraPhpIni`/`extraPhpExtensions`) rather than replacing it — so a
project can override a handful of directives (e.g. `xdebug.mode`, `memory_limit`) without repeating the
whole ini block. No opt-in needed: just drop a `php.ini` next to the project's `flake.nix` and enter the
shell.

## Quiet `symfony` shim

The shell always sets `SYMFONY_CLI_PHP_BINARY_PATH` (so the Symfony CLI uses the shell's PHP), and
`symfony-cli` unconditionally prints `PHP version selection is overridden by SYMFONY_CLI_PHP_BINARY_PATH`
on stderr when it is set, with no flag to silence it. The shell therefore puts a small `symfony` shim
first on `PATH`: it runs the **next** `symfony` found on `PATH` (the consumer's own `symfony-cli`, from
`extraPackages` or installed system-wide), drops that single line from stderr, and otherwise stays
transparent (arguments, stdout, exit code). It works from non-interactive subshells too (e.g. Makefile
recipes). If there is no other `symfony` on `PATH`, it exits with status 127.

## `lib.mkDevShell` parameters

| Name                 | Role                                                                                             | Default                                                |
|----------------------|--------------------------------------------------------------------------------------------------|--------------------------------------------------------|
| `pkgs`               | The consumer's own `nixpkgs` import (required)                                                   | —                                                      |
| `php`                | PHP derivation to use, e.g. `pkgs.php84` (required)                                              | —                                                      |
| `extraPhpExtensions` | Function `all: [...]` returning extra PHP extensions to enable, on top of nixpkgs' defaults      | `all: [ ]`                                             |
| `extraPhpIni`        | Raw `php.ini` directives, applied as-is (full override, not merged)                              | `date.timezone = Europe/Paris` + `memory_limit = 512M` |
| `extraPackages`      | Extra packages added to the shell, appended after `[ php composer symfony-shim ]`                | `[ ]`                                                  |
| `extraEnv`           | Extra static env vars, merged with the standard ones (`SYMFONY_CLI_PHP_BINARY_PATH` always wins) | `{ }`                                                  |
| `extraShellHook`     | Extra shell hook, appended after the standard version banner                                     | `""`                                                   |

## One nixpkgs pin for everyone

Each project's `flake.lock` freezes the revision of `nixpkgs` it was last locked with. When every project declares its
own `nixpkgs.url`, those revisions drift apart over time, and the Nix store ends up with several copies of the same
PHP major (e.g. 8.4.23 to 8.4.28) and of Composer.

With `nixpkgs.follows = "php-dev-shell/nixpkgs"`, the revision comes from this repository's `flake.lock`. The PHP
patch version is then the same everywhere, and two projects on the same PHP major share the same derivation in the
store.

The channel (`nixos-26.05`) is set once, in this repository's `flake.nix`. Moving to another release is a single
change here, followed by an update in each project.

The pin is only synchronized **when a project's lock is updated**: a project keeps the `php-dev-shell` revision (hence
the `nixpkgs` revision) it last locked until you update it.

## Migrating existing projects

`scripts/migration-report.py` is a **report-only** helper by default: it does not modify anything. For each project given (or
found with `--scan DIR`), it detects how the flake gets its `nixpkgs` and which PHP version it uses, computes the
minimal change needed to follow `php-dev-shell/nixpkgs`, and checks that the result still builds, on a temporary copy
of the `flake.nix` and against this checkout.

```sh
scripts/migration-report.py --scan ~/dev/php ~/dev/php/shplatform/lib/Akkalia --diff
```

Options: `--no-build` (detection only), `--diff` (show the proposed `flake.nix` changes), `--output FILE`,
`--dev-shell PATH` (checkout to build against). It also warns when a flake's PHP does not satisfy `composer.json`
or when a required PHP major is missing from nixpkgs.

Once the report looks right, `--apply` rewrites the `flake.nix` of the projects you name (explicit paths only, never
`--scan`). It refuses a project whose `flake.nix`/`flake.lock` have uncommitted changes, writes only after the build
test passed, and never commits: review the result with `git diff` in each project. Add `--update-lock` to also run
`nix flake update php-dev-shell` there; it is refused until this repository is pushed to GitHub, because the lock
fetches from GitHub.

```sh
scripts/migration-report.py --apply --update-lock ~/dev/php/matterbot ~/dev/php/rustine
```

Projects that inherit their `nixpkgs` from another flake (e.g. through `lib/Akkalia`) need no change of their own:
migrate the upstream flake first, then run `nix flake update <upstream>` in each of them.

## Update policy

The pin is bumped **weekly** (Mondays) by `.github/workflows/update-flake-lock.yml`, through a dedicated pull request:

- the workflow runs `nix flake update nixpkgs`, then `nix flake check`, which builds one dev shell per PHP major
  listed in `guaranteedPhp` (`flake.nix`). The PR is opened only if everything builds;
- the PR description carries the lock change and the closure diff of each shell
  (`scripts/closure-diff.sh`, based on `nix store diff-closures`);
- if a guaranteed PHP major has been removed from nixpkgs, the check fails, no PR is opened and an issue is raised:
  move the projects still using that version to [fossar/nix-phps](https://github.com/fossar/nix-phps), then drop the
  version from `guaranteedPhp`. Add a version there when a project starts using it.

`.github/workflows/ci.yml` runs `nix flake check` on Linux and macOS for every PR and push to `main`.

Setup on the GitHub repository:

- *Settings → Actions → General → Allow GitHub Actions to create and approve pull requests*, otherwise the bump PR
  cannot be created.
- A PR opened with the default `GITHUB_TOKEN` does not trigger other workflows, so `ci.yml` (hence the macOS check)
  does not run on it. To get that, create a personal access token or app token able to open PRs and store it as the
  `UPDATE_FLAKE_LOCK_TOKEN` secret; the workflow uses it automatically.
- Mark the `CI` checks as required in the `main` branch protection to make "all shells build" a merge condition.

After merging a bump, update the consumer projects with `nix flake update php-dev-shell`.

## Machine settings

The store only shrinks if old closures stop being referenced. Recommended setup (NixOS options, not a hand-edited
`nix.conf`):

```nix
# Daily GC. `nh clean` keeps the 3 latest generations and anything younger than
# 3 days. It conflicts with nix.gc.automatic, so use one or the other.
programs.nh.clean = {
  enable = true;
  dates = "daily";
  extraArgs = "--keep 3 --keep-since 3d";
};

# Hardlinks identical files across store paths. Equivalent to
# `auto-optimise-store = true`, but run as a daily job rather than on every write.
nix.optimise.automatic = true;
```

### `.direnv` and GC roots

nix-direnv registers each project's dev shell as a GC root in its `.direnv` directory, and the GC never collects what a
root references. After a bump, a project keeps its **previous** PHP and Composer in the store until its `.direnv` is
rebuilt.

- A project that is still in use rebuilds it by itself the next time you enter it (nix-direnv notices the new
  `flake.lock`), or immediately with `direnv reload`.
- For a dormant project, delete its `.direnv`: it is recreated the next time you enter the project, and its
  dependencies become collectable at the next GC.

  ```sh
  rm -rf ~/dev/old-project/.direnv
  ```

- `nix store gc --dry-run` shows how much the next GC would delete.

## Updating a consumer project

```sh
nix flake update php-dev-shell
```

This refreshes both `php-dev-shell` and the `nixpkgs` revision it carries (`nixpkgs` follows it, so it needs no
separate update).

### Bumping the pin (this repository)

```sh
nix flake update nixpkgs
nix flake check
```

Commit the new `flake.lock`, then update the consumer projects.

## Developing on this repo

```sh
direnv allow
nix flake check
nix develop .#smoke-test
```

## License

[MIT](./LICENSE)
