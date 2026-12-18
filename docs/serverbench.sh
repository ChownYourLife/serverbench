#!/usr/bin/env bash
# ServerBench for Linux
main() {
    set -euo pipefail
    if ! python3 -I -c 'import sys; sys.exit(sys.version_info < (3, 8))' 2>/dev/null; then
        echo 'ServerBench requires Python 3.8 or newer.' >&2
        exit 1
    fi

    local profile=quick
    case ${1:-} in
        quick|standard|full) profile=$1; shift ;;
    esac

    local url='https://raw.githubusercontent.com/ChownYourLife/serverbench/34117524e95a2cd02990325f3e248edb728d954d/serverbench.py'
    local digest='e69bf654abf0a815e6704832c09764a7d1b6c1a6bf5bcd98e0563a45a7f80c4b'
    script=$(mktemp)
    trap 'rm -f -- "$script"' EXIT
    curl -qfsSL --proto '=https' --max-time 45 --retry 2 "$url" -o "$script"
    local actual
    actual=$(sha256sum < "$script")
    if [[ ${actual%% *} != "$digest" ]]; then
        echo 'ServerBench checksum mismatch. The benchmark was not run.' >&2
        exit 1
    fi
    python3 -I "$script" --profile "$profile" "$@"
}

main "$@"
