#!/bin/bash
# Коммит очищенных кадров и push с повтором, если gh-pages успела уйти вперёд.
set -eu

cd "$(git rev-parse --show-toplevel)"

git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

git add clean reports seed-catalog.json
if [ -d inbox ] || git ls-files -- inbox | grep -q .; then
  git add -A -- inbox
fi
if git diff --cached --quiet; then
  echo "Изменений нет"
  exit 0
fi
git commit -m "Обновить поток B: стереть Алмалы/Almaly [brand-clean]"

export GIT_EDITOR=true
for attempt in 1 2 3 4 5; do
  set +e
  git push origin HEAD:gh-pages
  code=$?
  set -e
  if [ "$code" -eq 0 ]; then
    echo "Отправлено с попытки ${attempt}"
    exit 0
  fi
  echo "Ветка gh-pages обновилась, подстраиваю коммит (${attempt}/5)"
  git fetch origin gh-pages
  set +e
  git rebase origin/gh-pages
  rebase_code=$?
  set -e
  if [ "$rebase_code" -ne 0 ]; then
    python3 scripts/resolve_brand_rebase.py
    git add -- clean reports seed-catalog.json
    if [ -d inbox ] || git ls-files -- inbox | grep -q .; then
      git add -A -- inbox
    fi
    if git diff --cached --quiet && git diff --quiet; then
      git rebase --skip
    else
      git rebase --continue
    fi
  fi
done

echo "Не удалось отправить очистку: ветка обновлялась слишком часто" >&2
exit 1
