const claimsByChecksum = new Map();

const requiredFields = ['kind', 'scope', 'label', 'unit', 'value', 'source'];
const allowedFields = new Set([...requiredFields, 'group', 'related_source']);
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const nonempty = value => typeof value === 'string' && value.length > 0;
const natural = value => Number.isInteger(value) && value >= 0;
const matches = (value, pattern) => typeof value === 'string' && value.match(pattern)?.[0] === value;

function validCitation(source) {
  if (!Array.isArray(source) || source.length !== 6) return false;
  const [notice, attachment, digest, table, row, url] = source;
  return matches(notice, /^[0-9]{4}-[0-9]+$/) && natural(attachment) && attachment > 0 &&
    matches(digest, /^[0-9a-f]{64}$/) && natural(table) && natural(row) &&
    matches(url, /^https:\/\/www\.law\.go\.kr\/admRulInfoP\.do\?admRulSeq=[0-9]+$/);
}

function validClaim(claim) {
  if (!object(claim) || !requiredFields.every(field => Object.hasOwn(claim, field)) ||
      !Object.keys(claim).every(field => allowedFields.has(field))) return false;
  const {kind, scope, label, unit, value, source} = claim;
  return [kind, scope, label].every(nonempty) &&
    (!Object.hasOwn(claim, 'group') || typeof claim.group === 'string') &&
    (unit === null || typeof unit === 'string') &&
    (value === null || natural(value) && value > 0 || Array.isArray(value) && value.length > 0 && value.every(nonempty)) &&
    validCitation(source) && (!Object.hasOwn(claim, 'related_source') || validCitation(claim.related_source));
}

function checkedClaims(claims, revisions) {
  if (!object(claims) || !Array.isArray(revisions) ||
      Object.keys(claims).length !== revisions.length || new Set(revisions).size !== revisions.length ||
      !revisions.every(revision => Object.hasOwn(claims, revision) &&
        Array.isArray(claims[revision]) && claims[revision].length && claims[revision].every(validClaim))) {
    throw new Error('산정 근거의 개정 목록 또는 필드가 일치하지 않습니다.');
  }
  return claims;
}

function loadClaims(pin, loadPinned) {
  const key = JSON.stringify([pin.sha256, pin.revisions]);
  if (!claimsByChecksum.has(key)) {
    const request = {content: 'coverage/reviewed-claims.json', dataset: {sha256: pin.sha256}};
    const pending = loadPinned(request, value => checkedClaims(value, pin.revisions)).catch(error => {
      claimsByChecksum.delete(key);
      throw error;
    });
    claimsByChecksum.set(key, pending);
  }
  return claimsByChecksum.get(key);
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
