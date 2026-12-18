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

    local url='https://raw.githubusercontent.com/ChownYourLife/serverbench/a250d820b99038c6b15921551593b8f5eda796a4/serverbench.py'
    local digest='e5bae0ecbe47e76d556f268785f351c54bcf11e6a43ebd0e9c2040bbb96773dc'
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
