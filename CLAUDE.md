# php-dev-shell

Reusable Nix flake input providing a generic PHP dev shell (`lib.mkDevShell`)
for consumer projects.

## Nix files

- After editing `flake.nix` (or any `.nix` file in this repo), always run
  `nixfmt` to format it and check `nixd` diagnostics.
- Run `nix flake check` before considering a change complete — it evaluates both `devShells.<system>.default` and
  `devShells.<system>.smoke-test`, which together exercise the full `mkDevShell` API surface.

## Commits

Use [Conventional Commits](https://www.conventionalcommits.org/) for every commit
message on this repo (`feat:`, `fix:`, `docs:`, `refactor:`, `chore:`, ...).
