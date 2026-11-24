#!/bin/sh
# install.sh - macOS / Linux bootstrap for legacy-graph.
#
#   ./install.sh                     check Python 3.10+, then run install.py (creates .venv, installs everything needed)
#   ./install.sh --check             only report what is present and what is missing; changes nothing
#   ./install.sh --yes               do not ask before installing missing system software with the package manager
#   ./install.sh --with-codegraph    also make sure Node.js is present and install the pinned codegraph
#   ./install.sh --with-antlr        also make sure Java is present and install the pinned ANTLR tool
#   ./install.sh --with-tsql-parser  also install sqlfluff (optional T-SQL parser; two MPL-2.0 dependencies)
#   ./install.sh --python PATH       use this Python interpreter
#
#   ./install.sh --dev               also install the development and test requirements (requirements-dev.txt)
#
# Other options (--dry-run, --venv PATH) are passed to install.py; see `python install.py --help`.
# Missing system software (Python, Node.js, Java) is installed with the system package manager only after you confirm.

set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
YES=0
CHECK=0
PYTHON=""
WANT_NODE=0
WANT_JAVA=0

say() { printf '%s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

n=$#
while [ "$n" -gt 0 ]; do
  a=$1; shift; n=$((n - 1))
  case "$a" in
    -h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -y|--yes) YES=1 ;;
    --python)
      [ "$n" -gt 0 ] || die "--python needs a value"
      PYTHON=$1; shift; n=$((n - 1)) ;;
    --check) CHECK=1; set -- "$@" "$a" ;;
    --with-codegraph) WANT_NODE=1; set -- "$@" "$a" ;;
    --with-antlr) WANT_JAVA=1; set -- "$@" "$a" ;;
    *) set -- "$@" "$a" ;;
  esac
done

confirm() {
  [ "$YES" -eq 1 ] && return 0
  if [ -t 0 ]; then
    printf '%s [y/N] ' "$1"
    read -r ans || ans=n
    case "$ans" in y|Y|yes|YES) return 0 ;; esac
  else
    say "(not interactive: re-run with --yes to allow this)"
  fi
  return 1
}

python_ok() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; }

find_python() {
  if [ -n "$PYTHON" ]; then
    python_ok "$PYTHON" && { printf '%s\n' "$PYTHON"; return 0; }
    return 1
  fi
  for c in python3.13 python3.12 python3.11 python3.10 python3 python; do
    p=$(command -v "$c" 2>/dev/null) || continue
    python_ok "$p" && { printf '%s\n' "$p"; return 0; }
  done
  return 1
}

node_ok() {
  command -v node >/dev/null 2>&1 && command -v npm >/dev/null 2>&1 &&
    node -e 'process.exit(parseInt(process.versions.node, 10) >= 18 ? 0 : 1)' >/dev/null 2>&1
}

java_ok() { java -version >/dev/null 2>&1; }      # on macOS /usr/bin/java is a stub that fails when no JDK is installed

detect_pm() {
  case "$(uname -s)" in
    Darwin) if command -v brew >/dev/null 2>&1; then echo brew; else echo none; fi ;;
    Linux)
      for pm in apt-get dnf zypper pacman apk; do
        if command -v "$pm" >/dev/null 2>&1; then echo "$pm"; return; fi
      done
      echo none ;;
    *) echo none ;;
  esac
}

pm_command() {  # $1 = package manager, $2 = python | node | java
  case "$1/$2" in
    brew/python)   echo "brew install python@3.12" ;;
    brew/node)     echo "brew install node" ;;
    brew/java)     echo "brew install --cask temurin@17" ;;
    apt-get/python) echo "apt-get update && apt-get install -y python3 python3-venv python3-pip" ;;
    apt-get/node)  echo "apt-get install -y nodejs npm" ;;
    apt-get/java)  echo "apt-get install -y default-jre-headless" ;;
    dnf/python)    echo "dnf install -y python3 python3-pip" ;;
    dnf/node)      echo "dnf install -y nodejs npm" ;;
    dnf/java)      echo "dnf install -y java-17-openjdk-headless" ;;
    zypper/python) echo "zypper --non-interactive install python3 python3-pip" ;;
    zypper/node)   echo "zypper --non-interactive install nodejs npm" ;;
    zypper/java)   echo "zypper --non-interactive install java-17-openjdk-headless" ;;
    pacman/python) echo "pacman -S --noconfirm python python-pip" ;;
    pacman/node)   echo "pacman -S --noconfirm nodejs npm" ;;
    pacman/java)   echo "pacman -S --noconfirm jre-openjdk-headless" ;;
    apk/python)    echo "apk add python3 py3-pip" ;;
    apk/node)      echo "apk add nodejs npm" ;;
    apk/java)      echo "apk add openjdk17-jre-headless" ;;
    *) return 1 ;;
  esac
}

download_page() {
  case "$1" in
    python) echo "https://www.python.org/downloads/" ;;
    node)   echo "https://nodejs.org/" ;;
    java)   echo "https://adoptium.net/" ;;
  esac
}

# install_system KIND NAME: install with the package manager, after confirmation. Returns non-zero if not installed.
install_system() {
  kind=$1; name=$2
  pm=$(detect_pm)
  if [ "$pm" = none ] || ! cmd=$(pm_command "$pm" "$kind"); then
    say "  No supported package manager found. Install $name yourself: $(download_page "$kind")"
    return 1
  fi
  if [ "$CHECK" -eq 1 ]; then
    say "  Would install $name with: $cmd"
    return 1
  fi
  confirm "Install $name now with: $cmd ?" || { say "  Skipped. Install $name yourself ($(download_page "$kind")) and run this script again."; return 1; }
  if [ "$pm" = brew ] || [ "$(id -u)" -eq 0 ]; then
    sh -c "$cmd"
  elif command -v sudo >/dev/null 2>&1; then
    sudo sh -c "$cmd"
  else
    say "  Need root rights to run: $cmd (sudo is not available)"
    return 1
  fi
}

MISSING=0
say "Checking prerequisites..."

PY=$(find_python) || PY=""
if [ -z "$PY" ]; then
  say "  Python 3.10 or newer: NOT FOUND"
  if install_system python "Python 3.10 or newer"; then
    PY=$(find_python) || PY=""
    [ -n "$PY" ] || say "  Python was installed, but no 3.10+ interpreter is on PATH (the system's default Python may be older). Install Python 3.12 from $(download_page python) or with pyenv/uv, then run this script again."
  fi
fi
if [ -z "$PY" ]; then
  MISSING=1
else
  say "  Python: $PY ($("$PY" -c 'import sys; print(sys.version.split()[0])'))"
  if ! "$PY" -c 'import venv, ensurepip' >/dev/null 2>&1; then
    say "  venv/pip support for $PY: MISSING (on Debian/Ubuntu: apt-get install python3-venv)"
    install_system python "Python venv support" || MISSING=1
    "$PY" -c 'import venv, ensurepip' >/dev/null 2>&1 || MISSING=1
  fi
fi

if [ "$WANT_NODE" -eq 1 ]; then
  if node_ok; then say "  Node.js: $(node --version) with npm $(npm --version)"; else
    say "  Node.js 18+ and npm: NOT FOUND (needed for --with-codegraph)"
    install_system node "Node.js 18 or newer" && node_ok || MISSING=1
  fi
fi
if [ "$WANT_JAVA" -eq 1 ]; then
  if java_ok; then say "  Java: found"; else
    say "  Java 11+: NOT FOUND (needed for --with-antlr)"
    install_system java "Java 11 or newer" && java_ok || MISSING=1
  fi
fi

command -v git >/dev/null 2>&1 || say "  git: not found (only needed to clone repositories and record commit ids)"

if [ "$MISSING" -ne 0 ]; then
  say ""
  say "Some prerequisites are missing; nothing was installed by install.py."
  exit 2
fi

exec "$PY" "$HERE/install.py" "$@"
