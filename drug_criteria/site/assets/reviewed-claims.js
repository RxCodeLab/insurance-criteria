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

  const groups = new Map();
  for (const row of rows) {
    const group = row.group || '';
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group).push(row);
  }
  for (const [title, group] of groups) {
    if (title) details.append(el('p', title, 'claim-heading'));
    const list = el('ul', undefined, 'reviewed-claims');
    for (const claim of group) {
      const item = el('li', claim.label + ' · ');
      item.dataset.claim = JSON.stringify(claim);
      item.append(citationLink(claim.source, link));
      if (claim.related_source) {
        item.append(' · 참조 조항 ', citationLink(claim.related_source, link));
      }
      if (claim.source[0] !== member.notice_number && member.official_url && claim.source[5] !== member.official_url) {
        item.append(' (현행 판에 이어진 문구 · ', link(`제${member.notice_number}호 해당 조항`, member.official_url), ')');
      }
      list.append(item);
    }
    details.append(list);
  }
}

function citationLink([notice, attachment, , table, row, url], link) {
  return link(`제${notice}호 · 첨부 ${attachment} · 표 ${table} · 행 ${row}`, url);
}
