# Wrapper put in front of the real `symfony` binary inside the dev shell.
#
# symfony-cli unconditionally prints "PHP version selection is overridden by
# SYMFONY_CLI_PHP_BINARY_PATH" (no upstream flag to silence it) whenever that
# variable is set - which mkDevShell always does, on purpose. This filters
# that single line out of stderr and otherwise stays transparent (arguments,
# stdout and exit code). The real binary is the next `symfony` on PATH, so the
# consumer keeps full control over which symfony-cli it uses (e.g. the very
# same one that owns a long-running `symfony proxy`), and it works from
# non-interactive subshells (Makefile recipes) too.

self="$(readlink -f "$0")"
real=""
IFS=: read -ra dirs <<<"$PATH"
for dir in "${dirs[@]}"; do
  candidate="$dir/symfony"
  if [ -x "$candidate" ] && [ "$(readlink -f "$candidate")" != "$self" ]; then
    real="$candidate"
    break
  fi
done

if [ -z "$real" ]; then
  echo "symfony: no symfony binary found on PATH besides this wrapper" >&2
  exit 127
fi

# Only stderr goes through the filter: inside the group fd 3 is the caller's
# stdout, so the real stdout is sent straight there while the real stderr is
# piped into grep, whose own output is sent back to the caller's stderr.
{
  "$real" "$@" 2>&1 1>&3 3>&- |
    grep --line-buffered -v 'PHP version selection is overridden by SYMFONY_CLI_PHP_BINARY_PATH' 1>&2
  exit_code="${PIPESTATUS[0]}"
} 3>&1
exit "$exit_code"
