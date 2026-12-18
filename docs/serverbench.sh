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

    local url='https://raw.githubusercontent.com/ChownYourLife/serverbench/1e2bae33cdbfa43307fe53da48a10938a2a59bec/serverbench.py'
    local digest='70c79522125946c85d9a656a8f7e827f07f4801ddc5f0bc0d48486208d444495'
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
