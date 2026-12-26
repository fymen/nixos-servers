#!/usr/bin/env bash
# Run as a transient system service. Inputs are pinned by rollout.py and passed
# as positional arguments, never interpolated into the script.
set -euo pipefail
export LC_ALL=C
host=$1
old=$2
target=$3
shift 3
units=("$@")
export PATH="$old/sw/bin"
current() { readlink -e /run/current-system; }
default_system() { readlink -e /nix/var/nix/profiles/system; }

unchanged() {
  [[ $(hostname) == "$host" && $(default_system) == "$old" ]]
}

healthy() {
  local unit props
  for unit in "${units[@]}"; do
    props=$(timeout --kill-after=1s 3s systemctl --no-pager show -p LoadState,ActiveState,NRestarts "$unit.service") || return 1
    [[ $'\n'"$props"$'\n' == *$'\nLoadState=loaded\n'* &&
       $'\n'"$props"$'\n' == *$'\nActiveState=active\n'* &&
       $'\n'"$props"$'\n' == *$'\nNRestarts=0\n'* ]] || return 1
  done
}

stable() {
  local expected=$1 consecutive=0 i
  for ((i=0; i<12; i++)); do
    unchanged && [[ $(current) == "$expected" ]] || return 1
    if healthy; then
      consecutive=$((consecutive + 1))
      if ((consecutive == 3)); then
        unchanged && [[ $(current) == "$expected" ]]
        return
      fi
    else
      consecutive=0
    fi
    sleep 5
  done
  return 1
}

activate() {
  timeout --kill-after=15s 180s "$1/bin/switch-to-configuration" test
}

# Called by the EXIT trap while the trial is armed.
# shellcheck disable=SC2329
recover() {
  trap - EXIT
  trap '' INT TERM HUP
  local live
  live=$(current) || exit 23
  # A failed activation can change services before the current-system link.
  # Never overwrite a concurrent third generation or a changed profile.
  unchanged && [[ $live == "$old" || $live == "$target" ]] || exit 23
  if activate "$old" && stable "$old"; then
    exit 21
  fi
  exit 22
}

(( $# > 0 )) && [[ "$target" != "$old" ]] || exit 20
unchanged && [[ $(current) == "$old" ]] && healthy || exit 20
trap recover EXIT
trap 'exit 1' INT TERM HUP
activate "$target"
stable "$target"
trap - EXIT INT TERM HUP
exit 0
