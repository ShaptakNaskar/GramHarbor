#!/bin/sh
set -eu
umask 077

if [ "$#" -ne 1 ]; then
    printf 'Usage: sh scripts/install-native.sh INSTALL_ROOT\n' >&2
    exit 2
fi

source_root=$(git rev-parse --show-toplevel)
revision=$(git rev-parse --short=12 HEAD)
mkdir -p "$1/releases"
install_root=$(cd "$1" && pwd -P)
release="$install_root/releases/$revision"

if [ -e "$release" ] && [ ! -f "$release/.managed" ]; then
    printf 'Existing release directory has no GramHarbor marker. Review it before retrying.\n' >&2
    exit 1
fi
if [ ! -e "$release" ]; then
    staging=$(mktemp -d "$install_root/releases/.build.XXXXXXXX")
    archive="$staging/source.tar"
    git -C "$source_root" archive --format=tar --output="$archive" HEAD
    tar -xf "$archive" -C "$staging"
    rm -- "$archive"
    touch "$staging/.managed"
    mv -T -- "$staging" "$release"
fi
if [ ! -f "$release/.installed" ]; then
    python3 -m venv "$release/.venv"
    "$release/.venv/bin/python" -m pip install --upgrade pip
    "$release/.venv/bin/python" -m pip install "$release"
    touch "$release/.installed"
fi

next="$install_root/.current.$$"
ln -s "$release" "$next"
mv -Tf -- "$next" "$install_root/current"
printf 'Ready: %s\n' "$release"
