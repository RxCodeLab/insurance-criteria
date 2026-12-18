const claimsByChecksum = new Map();

function loadClaims(pin, loadPinned) {
  if (!claimsByChecksum.has(pin.sha256)) {
    const request = {content: 'coverage/reviewed-claims.json', dataset: {sha256: pin.sha256}};
    const pending = loadPinned(request, value => value).catch(error => {
      claimsByChecksum.delete(pin.sha256);
      throw error;
    });
    claimsByChecksum.set(pin.sha256, pending);
  }
  return claimsByChecksum.get(pin.sha256);
}

export async function renderClaims(details, member, pin, loadPinned, el, link) {
  const claims = await loadClaims(pin, loadPinned);
  const rows = claims[member.revision_id];
  if (!Array.isArray(rows) || !rows.length) throw new Error('개정의 산정 근거를 확인할 수 없습니다.');
  const tavi = rows.some(claim => claim.scope === 'child_service');
  const groups = tavi ? [
    ['행위 본인부담률', rows.filter(claim => claim.scope === 'child_service')],
    ['급여대상 · 다음 중 하나', rows.filter(claim =>
      ['age_branch', 'sts_branch', 'team_branch_excluding_ma5', 'surgical_ineligibility_branch'].includes(claim.scope))],
    ['인정 횟수와 별도 산정', rows.filter(claim =>
      ['first_procedure', 'protection_device', 'guide_wire'].includes(claim.scope))],
  ] : [['', rows]];
  for (const [title, group] of groups) {
    if (!group.length) continue;
    if (title) details.append(el('p', title, 'claim-heading'));
    const list = el('ul', undefined, 'reviewed-claims');
    for (const claim of group) {
      const [notice, attachment, , table, row, url] = claim.source;
      const item = el('li', claim.label + ' · ');
      item.dataset.claim = JSON.stringify(claim);
      item.append(link(`제${notice}호 · 첨부 ${attachment} · 표 ${table} · 행 ${row}`, url));
      if (tavi && notice !== member.notice_number && member.official_url && url !== member.official_url) {
        item.append(' (현행 판에 이어진 문구 · ', link(`제${member.notice_number}호 해당 조항`, member.official_url), ')');
      }
      list.append(item);
    }
    details.append(list);
  }
}
