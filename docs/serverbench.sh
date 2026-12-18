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
        quick|standard|full|vpn) profile=$1; shift ;;
    esac

    local url='https://raw.githubusercontent.com/ChownYourLife/serverbench/b3f2de829e7ac908575815a09c32988fba7b0e67/serverbench.py'
    local digest='5d022b1b4737f557da4ad022ed3df5d99c186827c4ffacee4d7beddfd289c4d8'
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
