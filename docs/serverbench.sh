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

    local url='https://raw.githubusercontent.com/ChownYourLife/serverbench/631bafd4972cc2dfc6c1c2a7584314962491aee2/serverbench.py'
    local digest='2ce53e75968d7163bf32bd6284fc872187a3e15dd8ff144e34a2de5361840513'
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
