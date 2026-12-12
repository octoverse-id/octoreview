#!/usr/bin/env bash
# Print the GitHub release notes for one published version (publish-image.yml, job
# github-release): the pull command, the digest and the tags it was promoted to, then the
# version's CHANGELOG section without its heading.
#
# It refuses rather than print thin notes. A missing or empty CHANGELOG section, or a
# digest that is not sha256:<64 hex>, fails the job before any release is created; a
# release published with empty notes or a wrong digest would have to be fixed by hand.
#
# Usage: scripts/release-notes.sh VERSION DIGEST TAGS [CHANGELOG]
#   VERSION    1.3.0 or 1.3.0-rc.1 (a leading v is dropped)
#   DIGEST     sha256:<64 hex>, the digest the release job promoted
#   TAGS       the promoted tags, space-separated ("1.3.0 1.3 latest")
#   CHANGELOG  defaults to the repository's CHANGELOG.md
# The image name comes from IMAGE (default ghcr.io/octoverse-id/octoreview).
# Exit codes: 0 printed | 1 no such section, or it is empty | 2 usage
set -euo pipefail

usage() {
  echo "usage: release-notes.sh VERSION DIGEST TAGS [CHANGELOG]" >&2
  exit 2
}
[ "$#" -ge 3 ] && [ "$#" -le 4 ] || usage
version=${1#v}
digest=$2
tags=$3
file=${4:-$(dirname "$0")/../CHANGELOG.md}
image=${IMAGE:-ghcr.io/octoverse-id/octoreview}

[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?$ ]] ||
  { echo "release-notes: '$version' is not X.Y.Z or X.Y.Z-rc.N" >&2; exit 2; }
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] ||
  { echo "release-notes: '$digest' is not a sha256 digest" >&2; exit 2; }
read -r -a tag_list <<<"$tags"
[ "${#tag_list[@]}" -gt 0 ] || { echo "release-notes: no tags given" >&2; exit 2; }
[ -r "$file" ] || { echo "release-notes: cannot read $file" >&2; exit 2; }

# The heading is matched with its closing bracket, so 1.3.0 never picks up 1.3.0-rc.1.
notes=$(awk -v want="## [$version]" '
  index($0, "## [") == 1 { if (found) exit; if (index($0, want) == 1) { found = 1; next } }
  found { print }
' "$file" | sed -e '/./,$!d')
[ -n "$(printf '%s' "$notes" | tr -d '[:space:]')" ] ||
  { echo "release-notes: CHANGELOG has no \"## [$version]\" section with entries" >&2; exit 1; }

label=tag
[ "${#tag_list[@]}" -gt 1 ] && label=tags
listed=""
for tag in "${tag_list[@]}"; do
  listed+="${listed:+, }\`:$tag\`"
done

printf '```\ndocker pull %s:%s\n```\n\n' "$image" "$version"
printf '`%s` (%s %s)\n\n' "$digest" "$label" "$listed"
printf '%s\n' "$notes"
