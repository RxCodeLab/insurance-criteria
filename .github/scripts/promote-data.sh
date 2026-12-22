#!/usr/bin/env bash
set -eo pipefail

cp -a candidate/canonical/. .
git --literal-pathspecs add -f --pathspec-from-file=candidate/canonical-paths --pathspec-file-nul
if [ -s candidate/canonical-withdrawals ]; then
  git --literal-pathspecs rm --pathspec-from-file=candidate/canonical-withdrawals --pathspec-file-nul
fi
if git diff --cached --quiet; then
  echo "changed=false" >> "$GITHUB_OUTPUT"
  exit 0
fi
if ! git diff --cached --quiet --no-renames -- . ':(top,exclude)data/**'; then
  echo "::error::데이터 경로 밖의 변경은 게시할 수 없습니다."
  exit 1
fi
git config user.name "RxCodeLab"
git config user.email "40620480+RxCodeLab@users.noreply.github.com"
base=$(git rev-parse HEAD)
git commit -m "급여기준 데이터 갱신"
for attempt in 1 2 3; do
  git fetch origin "$GITHUB_REF"
  upstream=$(git rev-parse FETCH_HEAD)
  if [ "$base" != "$upstream" ]; then
    if ! git rebase --onto "$upstream" "$base"; then
      git rebase --abort
      echo "::error::최신 브랜치에 데이터 변경을 적용하는 중 충돌했습니다."
      exit 1
    fi
    base=$upstream
  fi
  if ! git diff --quiet --no-renames "$upstream" HEAD -- . ':(top,exclude)data/**'; then
    echo "::error::최신 브랜치에 적용한 변경에 데이터 경로 밖의 파일이 포함되어 있습니다."
    exit 1
  fi
  if git diff --quiet "$upstream" HEAD; then
    echo "changed=false" >> "$GITHUB_OUTPUT"
    exit 0
  fi
  if git push origin "HEAD:$GITHUB_REF"; then
    echo "changed=true" >> "$GITHUB_OUTPUT"
    echo "tag=data-${GITHUB_RUN_ID}" >> "$GITHUB_OUTPUT"
    exit 0
  fi
done
echo "::error::데이터 변경 푸시가 3회 실패했습니다."
exit 1
