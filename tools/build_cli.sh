#!/usr/bin/env bash
# Builds the `crucible` CLI, stamped with the crucible-blood commit it comes from:
#
#   tools/build_cli.sh OUT [options of `blood build`]
#
# `crucible --version` says that commit, `generate blood --client` pins the client's runtime at it,
# and `crucible sdk` checks a Blood service's package.lock against it.
#
# Blood has no build script, so this writes the commit into `BUILD_REVISION` of a copy of the
# committed source and builds that; the checkout is not touched. Source with uncommitted changes
# is built as it is, without a commit, as is a copy of the source outside its repository.
set -euo pipefail

if [ $# -lt 1 ]; then
  echo "usage: tools/build_cli.sh OUT [options of \`blood build\`]" >&2
  exit 2
fi
out=$(realpath -m -- "$1")
shift
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
PATH="$PATH:$HOME/.blood/bin"
# What the CLI is compiled from. A change anywhere else leaves it the same.
sources=(compiler codegen runtime apps tools/sdk_release workspace.blood package.lock)

build_in() {
  mkdir -p "$(dirname "$out")"
  (cd "$1" && shift && blood build crucible.cli.main -o "$out" "$@")
}

if [ "$(git -C "$root" rev-parse --show-toplevel 2>/dev/null || true)" != "$root" ]; then
  echo "build_cli: $root is not a Git checkout of crucible-blood, so the build names no commit" >&2
  build_in "$root" "$@"
  exit
fi
changed=$(git -C "$root" status --porcelain --untracked-files=normal -- "${sources[@]}")
if [ -n "$changed" ]; then
  echo "build_cli: uncommitted changes, so the build names no commit:" >&2
  echo "$changed" >&2
  build_in "$root" "$@"
  exit
fi

commit=$(git -C "$root" rev-parse --verify HEAD)
copy=$(mktemp -d)
trap 'rm -rf "$copy"' EXIT
git -C "$root" archive "$commit" -- "${sources[@]}" | tar -x -C "$copy"
file=compiler/revision/revision.blood
stamped="const BUILD_REVISION: Option<str> = .Some(\"$commit\")"
git -C "$root" show "$commit:$file" | sed "s/const BUILD_REVISION: Option<str> = \.None/$stamped/" > "$copy/$file"
if ! grep -qF "$stamped" "$copy/$file"; then
  echo "build_cli: $file has no BUILD_REVISION to stamp" >&2
  exit 1
fi
build_in "$copy" "$@"
