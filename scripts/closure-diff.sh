#!/usr/bin/env bash
# Markdown diff of the closures of every `checks` shell between two flake refs.
#
# Usage: scripts/closure-diff.sh OLD_FLAKE_REF NEW_FLAKE_REF
#   e.g. scripts/closure-diff.sh path:/tmp/before path:.
#
# Builds the per-PHP-version shells of both refs and prints, for each, the
# `nix store diff-closures` output in a collapsible block. Used by the
# lock-update workflow to fill the pull request description.
set -euo pipefail

old=${1:?usage: closure-diff.sh OLD_FLAKE_REF NEW_FLAKE_REF}
new=${2:?usage: closure-diff.sh OLD_FLAKE_REF NEW_FLAKE_REF}

system=$(nix eval --impure --raw --expr builtins.currentSystem)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# Attribute names come from the new ref: a version that disappears from nixpkgs
# fails the build of the new ref long before this script is reached.
mapfile -t names < <(nix eval --json "$new#checks.$system" --apply builtins.attrNames | tr -d '[]"' | tr ',' '\n')

for name in "${names[@]}"; do
  echo "<details><summary><code>$name</code></summary>"
  echo
  echo '```'
  if nix build --no-link --print-out-paths "$old#checks.$system.$name" >"$tmp/old.path" 2>/dev/null; then
    nix build --no-link --print-out-paths "$new#checks.$system.$name" >"$tmp/new.path"
    # nix colors sizes even when piped; strip the escape codes for the PR body.
    diff=$(nix store diff-closures "$(cat "$tmp/old.path")" "$(cat "$tmp/new.path")" | sed 's/\x1b\[[0-9;]*m//g' || true)
    # Keep the pull request body well under GitHub's 65536 characters limit.
    printf '%s\n' "${diff:-No change.}" | head -c 8000
  else
    echo "(the previous revision has no \`$name\` shell: nothing to compare with)"
  fi
  echo '```'
  echo
  echo "</details>"
  echo
done
