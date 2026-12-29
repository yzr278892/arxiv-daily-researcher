#!/usr/bin/env bash
set -euo pipefail

repository="$1"
version="$2"
digests="$3"
images=("ghcr.io/$repository" "ghcr.io/$repository-config-panel")
targets=(worker webui)
amd64_refs=()
arm64_refs=()
verified_platforms=()
version_digests=()
previous_latest=()

platform_digests() {
    jq -ce '
        [.manifests[] | select(.platform.os != "unknown") |
            {platform: (.platform.os + "/" + .platform.architecture), digest}] |
        sort_by(.platform) |
        select(map(.platform) == ["linux/amd64", "linux/arm64"] and
               all(.[]; .digest | test("^sha256:[0-9a-f]{64}$")))
    '
}

inspect_manifest() {
    local reference="$1" manifest
    if manifest="$(docker buildx imagetools inspect "$reference" --format '{{json .Manifest}}' 2>&1)"; then
        printf '%s\n' "$manifest"
    elif [[ "$manifest" == *"manifest unknown"* || "$manifest" == *"$reference: not found"* ]]; then
        return 3
    else
        printf '%s\n' "$manifest" >&2
        return 1
    fi
}

manifest_digest() {
    jq -er '.digest | select(test("^sha256:[0-9a-f]{64}$"))'
}

verified_version_digest() {
    local reference="$1" manifest="$2" expected_platforms="$3"
    if [[ "$(platform_digests <<< "$manifest")" != "$expected_platforms" ]]; then
        echo "$reference does not match the verified platform digests." >&2
        return 1
    fi
    manifest_digest <<< "$manifest"
}

retag_latest() {
    local image="$1" digest="$2" observed attempt
    for attempt in 1 2 3; do
        # Check the observed state even after an error. A registry can accept
        # the tag before the client loses its connection.
        docker buildx imagetools create --prefer-index=false -t "$image:latest" "$image@$digest" || true
        if observed="$(inspect_manifest "$image:latest" | manifest_digest)" && [[ "$observed" == "$digest" ]]; then
            return 0
        fi
        echo "Could not verify $image:latest at $digest (attempt $attempt)" >&2
    done
    return 1
}

restore_latest() {
    local i current manifest
    for i in "${!images[@]}"; do
        if manifest="$(inspect_manifest "${images[i]}:latest")"; then
            current="$(manifest_digest <<< "$manifest")" || current=""
        elif [[ "$?" == 3 && "${previous_latest[i]}" == "missing" ]]; then
            continue
        else
            echo "Could not verify current ${images[i]}:latest during recovery." >&2
            continue
        fi
        if [[ -z "$current" ]]; then
            echo "Invalid current digest for ${images[i]}:latest during recovery." >&2
            continue
        fi
        if [[ "$current" == "${previous_latest[i]}" ]]; then
            continue
        fi
        if [[ "$current" != "${version_digests[i]}" ]]; then
            echo "${images[i]}:latest was changed separately. Review its current digest $current." >&2
        elif [[ "${previous_latest[i]}" == "missing" ]]; then
            echo "${images[i]}:latest had no previous digest to restore." >&2
        elif retag_latest "${images[i]}" "${previous_latest[i]}"; then
            echo "Restored ${images[i]}:latest to ${previous_latest[i]}."
        else
            echo "Could not restore ${images[i]}:latest to ${previous_latest[i]}." >&2
        fi
    done
}

for i in "${!images[@]}"; do
    image="${images[i]}"
    target="${targets[i]}"
    amd64="$(< "$digests/release-image-digests-amd64/$target")"
    arm64="$(< "$digests/release-image-digests-arm64/$target")"
    if [[ ! "$amd64" =~ ^sha256:[0-9a-f]{64}$ || ! "$arm64" =~ ^sha256:[0-9a-f]{64}$ ]]; then
        echo "Missing or invalid verified digests for $target" >&2
        exit 1
    fi
    amd64_refs+=("$image@$amd64")
    arm64_refs+=("$image@$arm64")
    if ! platforms="$(docker buildx imagetools create --dry-run "$image@$amd64" "$image@$arm64" |
        platform_digests)"; then
        echo "Verified $target image must contain both Linux platforms" >&2
        exit 1
    fi
    verified_platforms+=("$platforms")
done

# Inspect both tags before writes. A retry can reuse an exact version manifest,
# including one left by a partial publish, but cannot replace a fixed tag.
for i in "${!images[@]}"; do
    image="${images[i]}"
    reference="$image:$version"
    if manifest="$(inspect_manifest "$reference")"; then
        version_digests[i]="$(verified_version_digest "$reference" "$manifest" "${verified_platforms[i]}")"
    elif [[ "$?" == 3 ]]; then
        version_digests[i]="missing"
    else
        echo "Could not check the existing $reference." >&2
        exit 1
    fi

    if manifest="$(inspect_manifest "$image:latest")"; then
        digest="$(manifest_digest <<< "$manifest")"
    elif [[ "$?" == 3 ]]; then
        digest="missing"
    else
        echo "Could not record the previous $image:latest. Both latest tags are preserved." >&2
        exit 1
    fi
    previous_latest+=("$digest")
done

for i in "${!images[@]}"; do
    reference="${images[i]}:$version"
    if [[ "${version_digests[i]}" == "missing" ]]; then
        docker buildx imagetools create -t "$reference" "${amd64_refs[i]}" "${arm64_refs[i]}" || true
        if ! manifest="$(inspect_manifest "$reference")"; then
            echo "Could not verify $reference. Rerun with these verified image digests." >&2
            exit 1
        fi
        version_digests[i]="$(verified_version_digest "$reference" "$manifest" "${verified_platforms[i]}")"
    fi
    echo "$reference verified at ${version_digests[i]}, previous latest ${previous_latest[i]}"
done

for i in "${!images[@]}"; do
    if [[ "${previous_latest[i]}" != "${version_digests[i]}" ]] &&
        ! retag_latest "${images[i]}" "${version_digests[i]}"; then
        restore_latest
        echo "Latest promotion incomplete. Rerun with these verified image digests." >&2
        exit 1
    fi
done

for i in "${!images[@]}"; do
    if ! digest="$(inspect_manifest "${images[i]}:latest" | manifest_digest)" ||
        [[ "$digest" != "${version_digests[i]}" ]]; then
        restore_latest
        echo "Latest pair could not be verified. Rerun with these verified image digests." >&2
        exit 1
    fi
done
