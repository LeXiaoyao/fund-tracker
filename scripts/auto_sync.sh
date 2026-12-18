#!/bin/bash
set -euo pipefail
umask 077
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export GIT_TERMINAL_PROMPT=0 GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=20"
cd "$HOME/workspace/fund-tracker"
mkdir -p logs
log=logs/sync.log
rotate() {
  if [[ -f "$log" && $(stat -f %z "$log") -gt 5242880 ]]; then mv -f "$log" "$log.1"; fi
}
rotate
exec >>"$log" 2>&1
trap 'rc=$?; echo "$(date) exit=$rc"; rotate' EXIT
echo "$(date) sync"
[[ $(git branch --show-current) == main ]]
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || { echo "Tracked edits present"; exit 1; }
git pull --rebase origin main
(
  unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY
  export NO_PROXY='*' no_proxy='*'
  .venv/bin/python scripts/fetch_and_build.py --mode all
)
if [[ -n "$(git status --porcelain -- docs/data/)" ]]; then
  git add docs/data/
  git commit -m "chore(data): auto sync $(date '+%Y-%m-%d %H:%M')"
fi
# Retry a previously committed update after a transient push failure.
if [[ $(git rev-list --count origin/main..HEAD) -gt 0 ]]; then
  git push origin main
fi
.venv/bin/python scripts/notify.py
