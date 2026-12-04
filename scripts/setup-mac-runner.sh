#!/usr/bin/env bash
# Set up this Mac as the GitHub Actions runner of job-noti (free, unlimited minutes; README,
# "Running it for free", option 2). Safe to run again: it skips what is already done.
#
#   scripts/setup-mac-runner.sh             install, register (asks for the token) and start the runner
#   scripts/setup-mac-runner.sh --status    show whether the runner is installed and running
#   scripts/setup-mac-runner.sh --uninstall stop and unregister it (asks for a removal token)
#
# The registration token: GitHub -> the repository -> Settings -> Actions -> Runners -> New
# self-hosted runner -> the value after `--token` in the "Configure" box (valid for one hour).
# Then set the repository variable RUNNER_LABEL = job-noti (Settings -> Secrets and variables ->
# Actions -> Variables) so the workflow runs here every hour.
set -euo pipefail

LABEL="job-noti"
DIR="${JOBNOTI_RUNNER_DIR:-$HOME/actions-runner-job-noti}"
say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
die() { printf '\n\033[31mError:\033[0m %s\n' "$*" >&2; exit 1; }
ask() { local a; read -r -p "$1 [y/N] " a; [[ "$a" =~ ^[Yy] ]]; }

[ "$(uname -s)" = "Darwin" ] || die "this script is for macOS (on Linux, follow GitHub's runner instructions)"
case "$(uname -m)" in
  arm64) ARCH="osx-arm64" ;;
  x86_64) ARCH="osx-x64" ;;
  *) die "unsupported CPU $(uname -m)" ;;
esac

repo_slug() {
  local url
  url=$(git -C "$(dirname "$0")/.." remote get-url origin 2>/dev/null || true)
  url=${url%.git}
  url=${url#*github.com[:/]}
  [ -n "${REPO:-}" ] && url=$REPO
  [[ "$url" =~ ^[^/]+/[^/]+$ ]] || die "could not tell the repository; run with REPO=owner/name $0"
  echo "$url"
}

status() {
  if [ -f "$DIR/.runner" ]; then
    echo "Runner installed in $DIR"
    (cd "$DIR" && ./svc.sh status) || true
  else
    echo "No runner installed in $DIR"
  fi
}

uninstall() {
  [ -f "$DIR/.runner" ] || die "no runner in $DIR"
  say "Removal token: Settings -> Actions -> Runners -> the runner -> Remove -> the token shown"
  read -r -s -p "Removal token: " token; echo
  (cd "$DIR" && ./svc.sh stop || true; ./svc.sh uninstall || true; ./config.sh remove --token "$token")
  say "Unregistered. Delete $DIR to free the space, and delete the RUNNER_LABEL variable so GitHub's runners take over."
}

case "${1:-}" in
  --status) status; exit 0 ;;
  --uninstall) uninstall; exit 0 ;;
  "") ;;
  *) die "unknown option $1 (use --status or --uninstall)" ;;
esac

REPO=$(repo_slug)
say "Setting up a job-noti runner for github.com/$REPO in $DIR"

# 1. Command-line tools (git) ---------------------------------------------------------------------
if ! xcode-select -p >/dev/null 2>&1; then
  say "Installing Apple's command-line tools (git). Finish the dialog, then run this script again."
  xcode-select --install || true
  exit 0
fi

# 2. Python 3.10+ --------------------------------------------------------------------------------
py=""
for c in python3.12 /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 python3.13 \
         /opt/homebrew/bin/python3.13 /usr/local/bin/python3.13 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    py=$(command -v "$c"); break
  fi
done
if [ -z "$py" ]; then
  if command -v brew >/dev/null 2>&1; then
    say "Installing Python 3.12 with Homebrew"
    brew install python@3.12
    py=$(brew --prefix python@3.12)/bin/python3.12
  else
    die "no Python 3.10+ found. Install Homebrew (https://brew.sh), then: brew install python@3.12, and run this again"
  fi
fi
echo "Python: $py ($("$py" -V))"

# 3. The runner ----------------------------------------------------------------------------------
if [ -f "$DIR/.runner" ]; then
  echo "Runner already registered in $DIR"
else
  mkdir -p "$DIR"
  cd "$DIR"
  if [ ! -x ./config.sh ]; then
    say "Downloading the GitHub Actions runner"
    release=$(curl -fsSL https://api.github.com/repos/actions/runner/releases/latest) \
      || die "could not reach api.github.com"
    ver=$(printf '%s' "$release" | "$py" -c 'import json,sys; print(json.load(sys.stdin)["tag_name"].lstrip("v"))')
    # The release notes list "actions-runner-osx-arm64-<ver>.tar.gz <sha256>" (and, in the raw text,
    # "<!-- BEGIN SHA osx-arm64 --><sha256>" markers): either one is accepted.
    sha=$(printf '%s' "$release" | ARCH="$ARCH" VER="$ver" "$py" -c '
import json, os, re, sys
b = json.load(sys.stdin)["body"]
a, v = re.escape(os.environ["ARCH"]), re.escape(os.environ["VER"])
m = re.search(r"BEGIN SHA " + a + r" -->\s*([0-9a-f]{64})", b) or re.search(r"actions-runner-" + a + "-" + v + r"\.tar\.gz\W+([0-9a-f]{64})", b)
print(m.group(1) if m else "")')
    [ -n "$sha" ] || die "could not find the published checksum of runner $ver. Use the commands GitHub shows under Settings -> Actions -> Runners -> New self-hosted runner (macOS) in $DIR, then run this again"
    tarball="actions-runner-$ARCH-$ver.tar.gz"
    curl -fL -o "$tarball" "https://github.com/actions/runner/releases/download/v$ver/$tarball"
    got=$(shasum -a 256 "$tarball" | cut -d' ' -f1)
    [ "$got" = "$sha" ] || { rm -f "$tarball"; die "checksum mismatch for $tarball (expected $sha, got $got)"; }
    tar xzf "$tarball"
    rm -f "$tarball"
    echo "Runner $ver downloaded and verified"
  fi
  say "Registration token: Settings -> Actions -> Runners -> New self-hosted runner -> the value after --token"
  read -r -s -p "Token (hidden): " token; echo
  [ -n "$token" ] || die "no token given"
  name="$(scutil --get ComputerName 2>/dev/null | tr -cs 'A-Za-z0-9-' '-' || hostname -s)job-noti"
  ./config.sh --unattended --url "https://github.com/$REPO" --token "$token" \
    --name "$name" --labels "$LABEL" --work _work --replace
fi

# 4. Start at login, keep running ------------------------------------------------------------------
cd "$DIR"
if ./svc.sh status 2>/dev/null | grep -qi "started"; then
  echo "Runner service already running"
else
  ./svc.sh install || true
  ./svc.sh start
fi

# 5. Sleep ----------------------------------------------------------------------------------------
say "Sleep: the runner only works while the Mac is awake (with the lid closed it sleeps unless an external display is attached)."
echo "Current settings on the power adapter:"
pmset -g custom 2>/dev/null | awk '/AC Power/{p=1} p && /^ (sleep|disksleep|displaysleep) /' || true
if ask "Never sleep while on the power adapter (display can still turn off)? Runs: sudo pmset -c sleep 0 disksleep 0"; then
  sudo pmset -c sleep 0 disksleep 0
  echo "Done. On battery the Mac still sleeps as before."
fi

say "Last step, on GitHub: Settings -> Secrets and variables -> Actions -> Variables -> New variable:"
echo "  RUNNER_LABEL = $LABEL"
echo "From then on the workflow runs here every hour (and GitHub's runners take over again if you delete it)."
echo "Check: $0 --status   ·   Logs: $DIR/_diag   ·   Remove: $0 --uninstall"
