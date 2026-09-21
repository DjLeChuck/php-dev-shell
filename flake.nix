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
        in
        pkgs.mkShell {
          packages = [
            phpEnv
            phpEnv.packages.composer
          ]
          ++ extraPackages;

          env = extraEnv // {
            SYMFONY_CLI_PHP_BINARY_PATH = "${phpEnv}/bin/php";
          };

          shellHook = ''
            echo "PHP         ${phpEnv.version}"
            echo "Composer    ${phpEnv.packages.composer.version}"
          ''
          + extraShellHook;
        };
    in
    {
      lib.mkDevShell = mkDevShell;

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
