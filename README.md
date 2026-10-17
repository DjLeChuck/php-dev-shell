# php-dev-shell

A generic, reusable [Nix flake](https://nixos.wiki/wiki/Flakes) input providing a PHP

+ Composer dev shell, meant to be consumed by any PHP project via its own `flake.nix`.

The point of centralizing this in one repository is that a change made here — say, tweaking a default `php.ini`
setting — can be pulled into every consumer project with a single `nix flake lock --update-input php-dev-shell`, instead
of editing each project's `flake.nix` by hand.

No PHP version, extension, or package is imposed by default: everything is provided by the consuming project through
`lib.mkDevShell`.

## Usage

Minimal example — just pick a PHP version:

```nix
{
  description = "my-project dev shell (PHP 8.4)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
    php-dev-shell = {
      url = "github:DjLeChuck/php-dev-shell";
      inputs.nixpkgs.follows = "nixpkgs";
    };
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

`inputs.nixpkgs.follows = "nixpkgs"` should always be kept: without it, the consumer's
`flake.lock` would end up with two distinct `nixpkgs` pins (extra weight, risk of drift), with no benefit since the
`pkgs` actually used by `mkDevShell` is always the consumer's own.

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

## Updating a consumer project

```sh
nix flake lock --update-input php-dev-shell
```

## Developing on this repo

```sh
direnv allow
nix flake check
nix develop .#smoke-test
```

## License

[MIT](./LICENSE)
