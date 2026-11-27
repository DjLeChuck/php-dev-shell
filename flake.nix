{
  description = "Generic, reusable Nix dev shell for PHP projects (per-project PHP version, extensions, packages and shell config)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
  };

  outputs =
    { self, nixpkgs, ... }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "x86_64-darwin"
        "aarch64-darwin"
      ];
      forEachSystem = f: nixpkgs.lib.genAttrs systems f;

      # PHP majors that consumer projects rely on. Each one gets a `checks`
      # entry building its default shell, so that when nixpkgs drops one of them
      # the nixpkgs bump fails here (instead of in a consumer project) and the
      # consumers concerned can move to fossar/nix-phps. Add a version when a
      # project starts using it; remove it once no project does.
      guaranteedPhp = [
        "php82"
        "php83"
        "php84"
        "php85"
      ];

      mkDevShell =
        {
          pkgs,
          # PHP derivation chosen by the consumer (e.g. pkgs.php84). No default:
          # the version must never silently get pinned inside this lib.
          php,
          # Always a function `all: [...]`, never a raw list (an older SHP lib had
          # that shape and broke on every nixpkgs bump).
          extraPhpExtensions ? (all: [ ]),
          # Raw ini string, applied as-is (no merge on the lib's side). Non-empty
          # default: already covers date.timezone/memory_limit. A consumer that
          # needs more (e.g. opcache) provides its own full block, repeating these
          # two lines if it wants to keep them — this is a total override, not an
          # addition.
          extraPhpIni ? ''
            date.timezone = Europe/Paris
            memory_limit = 512M
          '',
          # Extra packages, appended after [ php composer ].
          extraPackages ? [ ],
          # Static env vars, merged with `//`. SYMFONY_CLI_PHP_BINARY_PATH is
          # always re-applied last, so it can never be overridden by mistake.
          extraEnv ? { },
          # Extra shell hook, appended AFTER the standard hook (version banner),
          # never replacing it.
          extraShellHook ? "",
        }:
        let
          phpEnv = php.buildEnv {
            extensions = { enabled, all }: enabled ++ extraPhpExtensions all;
            extraConfig = extraPhpIni;
          };

          # `symfony` shim silencing the "PHP version selection is overridden
          # by SYMFONY_CLI_PHP_BINARY_PATH" notice, since this lib always sets
          # that variable. It delegates to the next `symfony` on PATH, so it
          # does nothing (exit 127) if the consumer has no symfony-cli at all.
          #
          # bashOptions is empty on purpose: the script reads the exit code of
          # the real binary through PIPESTATUS, which `set -e`/`pipefail` would
          # short-circuit whenever grep filters every line out (exit 1).
          symfonyQuiet = pkgs.writeShellApplication {
            name = "symfony";
            runtimeInputs = [
              pkgs.coreutils
              pkgs.gnugrep
            ];
            bashOptions = [ ];
            text = builtins.readFile ./symfony-quiet.sh;
          };
        in
        pkgs.mkShell {
          packages = [
            phpEnv
            phpEnv.packages.composer
            symfonyQuiet
          ]
          ++ extraPackages;

          env = extraEnv // {
            SYMFONY_CLI_PHP_BINARY_PATH = "${phpEnv}/bin/php";
          };

          shellHook = ''
            echo "PHP         ${phpEnv.version}"
            echo "Composer    ${phpEnv.packages.composer.version}"

            # a php.ini at the consumer project's root, when present, is merged
            # on top of the shell's own php.ini rather than replacing it.
            # PHP_INI_SCAN_DIR scans both directories in order, and only the
            # second one is project-controlled, so its directives are parsed
            # last and win.
            if [ -f "$PWD/php.ini" ]; then
              export PHP_INI_SCAN_DIR="${phpEnv}/lib:$PWD"
            fi
          ''
          + extraShellHook;
        };
    in
    {
      lib.mkDevShell = mkDevShell;

      # One shell per guaranteed PHP major, built by `nix flake check` and CI. A
      # missing attribute fails the evaluation, which is the alert we want.
      checks = forEachSystem (
        system:
        let
          pkgs = import nixpkgs { inherit system; };
        in
        nixpkgs.lib.genAttrs guaranteedPhp (
          attr:
          mkDevShell {
            inherit pkgs;
            php = pkgs.${attr};
          }
        )
      );

      # Self-test devShells: `default` is trivial, `smoke-test` exercises the
      # whole API surface (including an extraPhpIni override) so that
      # `nix flake check` catches a regression before any consumer project does.
      devShells = forEachSystem (
        system:
        let
          pkgs = import nixpkgs { inherit system; };
        in
        {
          default = mkDevShell {
            inherit pkgs;
            php = pkgs.php84;
          };

          smoke-test = mkDevShell {
            inherit pkgs;
            php = pkgs.php84;
            extraPhpExtensions = all: with all; [ xsl ];
            extraPhpIni = ''
              date.timezone = Europe/Paris
              memory_limit = 1G
            '';
            extraPackages = [ pkgs.hello ];
            extraEnv.SMOKE_TEST = "1";
            extraShellHook = ''
              echo "smoke-test shellHook ok"
            '';
          };
        }
      );
    };
}
