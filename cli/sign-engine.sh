#!/bin/zsh
set -euo pipefail

engine="$1"
[[ -f "$engine" ]] || { print -ru2 -- "missing engine: $engine"; exit 1; }
[[ "$OSTYPE" == darwin* ]] || exit 0
identifier=dev.switchback.cli
export LC_ALL=C
kind="$(/usr/bin/file -b "$engine")"
[[ "$kind" == Mach-O* ]] || exit 0

if details="$(/usr/bin/codesign -dv "$engine" 2>&1)"; then
  if ! grep -Fqx 'Signature=adhoc' <<< "$details"; then
    exec /usr/bin/codesign --verify --strict -R="identifier \"$identifier\"" "$engine"
  fi
elif [[ "$details" != *"code object is not signed at all"* ]]; then
  print -u2 -r -- "$details"
  exit 1
fi
/usr/bin/codesign --force -s - --identifier "$identifier" "$engine"
/usr/bin/codesign --verify --strict -R="identifier \"$identifier\"" "$engine"
