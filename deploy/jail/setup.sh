#!/usr/bin/env bash
# Prepare a Debian or Ubuntu Linux host to run the runner jail (docs/engine.md, section 3).
#
#   sudo deploy/jail/setup.sh [orchestrator-user]
#   deploy/jail/setup.sh --allocate-subid <subid-file> <user>
set -euo pipefail

allocate_subid() {
	local file=$1 user=$2
	[ -f "$file" ] || {
		echo "165536-231071"
		return 0
	}
	awk -F: -v target="$user" '
	NF >= 3 && $2 ~ /^[0-9]+$/ && $3 ~ /^[0-9]+$/ {
		n++
		users[n] = $1
		starts[n] = $2 + 0
		ends[n] = $2 + $3 - 1
		counts[n] = $3 + 0
		if ($1 == target) {
			have++
			my_idx = n
		}
		if (ends[n] + 1 > next_start) {
			next_start = ends[n] + 1
		}
	}
	END {
		if (have > 0) {
			if (counts[my_idx] < 65536) {
				printf "%s: %s has fewer than 65536 subordinate IDs (%d)\n", FILENAME, target, counts[my_idx] > "/dev/stderr"
				exit 1
			}
			for (i = 1; i <= n; i++) {
				if (i != my_idx && starts[my_idx] <= ends[i] && starts[i] <= ends[my_idx]) {
					printf "%s: %s overlaps %s (%d-%d)\n", FILENAME, target, users[i], starts[i], ends[i] > "/dev/stderr"
					exit 1
				}
			}
			exit 0
		}
		cand = 165536
		for (step = 0; step <= n + 1; step++) {
			conflict = 0
			for (i = 1; i <= n; i++) {
				if (cand <= ends[i] && starts[i] <= cand + 65535) {
					if (ends[i] + 1 > cand) {
						cand = ends[i] + 1
					}
					conflict = 1
				}
			}
			if (!conflict) {
				printf "%d-%d\n", cand, cand + 65535
				exit 0
			}
		}
		exit 1
	}
	' "$file"
}

if [ "${1:-}" = "--allocate-subid" ]; then
	allocate_subid "$2" "$3"
	exit 0
fi

here=$(cd "$(dirname "$0")" && pwd)
target_user=${1:-${SUDO_USER:-$(id -un)}}

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y --no-install-recommends bubblewrap dbus-user-session uidmap

subuid_range=$(allocate_subid /etc/subuid "$target_user")
if [ -n "$subuid_range" ]; then
	usermod --add-subuids "$subuid_range" "$target_user"
fi
subgid_range=$(allocate_subid /etc/subgid "$target_user")
if [ -n "$subgid_range" ]; then
	usermod --add-subgids "$subgid_range" "$target_user"
fi

if [ "$(sysctl -n kernel.apparmor_restrict_unprivileged_userns 2>/dev/null || echo 0)" = "1" ] &&
	command -v apparmor_parser >/dev/null 2>&1; then
	install -m 0644 "$here/bwrap.conf" /etc/apparmor.d/bwrap
	apparmor_parser -r /etc/apparmor.d/bwrap
fi
