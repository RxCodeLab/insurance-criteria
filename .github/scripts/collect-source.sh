#!/usr/bin/env bash
collection_root="$GITHUB_WORKSPACE/.collection"

source_paths() {
  case "$1" in
    law) paths=(data/raw data/versions.json) ;;
    mfds) paths=(data/mfds data/cautions) ;;
    benefit) paths=(data/raw_benefit data/versions_benefit.json data/lineage_benefit.json data/board_benefit.json data/raw_benefit_rules data/versions_benefit_rules.json) ;;
    hira) paths=(data/raw_hira) ;;
    hira_products) paths=(data/hira_products data/hira_products.json data/hira_products.manifest.json) ;;
    *) return 2 ;;
  esac
}

stage_collection() {
  local source="$1" stage="$collection_root/$1" path
  source_paths "$source"
  mkdir -p "$stage/data"
  cp -a "$GITHUB_WORKSPACE/drug_criteria" "$stage/"
  for path in "${paths[@]}"; do
    if [[ -e "$GITHUB_WORKSPACE/$path" ]]; then
      cp -a "$GITHUB_WORKSPACE/$path" "$stage/data/"
    fi
  done
}

fetch_staged() {
  local source="$1" status=0 classification=structural
  shift
  local stage="$collection_root/$source"
  local failures="$stage/failures"
  (
    cd "$stage" || exit
    export COLLECTION_FAILURES="$failures"
    "$@"
  ) || status=$?
  if (( status != 0 )); then
    if [[ -f "$failures" ]] && grep -Fxq structural "$failures"; then
      classification=structural
    elif (( status == 124 || status == 137 )) || { [[ -f "$failures" ]] && grep -Fxq transient "$failures"; }; then
      classification=transient
    fi
    printf 'failure_class=%s\n' "$classification" >> "$GITHUB_OUTPUT"
  fi
  return "$status"
}

promote_source() {
  local source="$1" stage="$collection_root/$1" path
  source_paths "$source"
  for path in "${paths[@]}"; do
    if [[ -e "$stage/$path" ]]; then
      if [[ -d "$path" ]]; then mv "$path" "$stage/previous-$(basename "$path")"; fi
      mv "$stage/$path" "$path"
    fi
  done
}
