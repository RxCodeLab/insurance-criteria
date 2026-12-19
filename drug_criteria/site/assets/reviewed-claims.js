const claimsByChecksum = new Map();

const requiredFields = ['kind', 'scope', 'label', 'unit', 'value', 'source'];
const allowedFields = new Set([...requiredFields, 'group', 'related_source', 'item']);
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
    (!Object.hasOwn(claim, 'item') || nonempty(claim.item)) &&
    (unit === null || typeof unit === 'string') &&
    (value === null || natural(value) && value > 0 || Array.isArray(value) && value.length > 0 && value.every(nonempty)) &&
    validCitation(source) && (!Object.hasOwn(claim, 'related_source') || validCitation(claim.related_source));
}

function hasFractionalNumberToken(text) {
  const tokens = /"(?:[^"\\]|\\.)*"|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)/g;
  for (const [, number] of text.matchAll(tokens)) {
    if (number && /[.eE]/.test(number)) return true;
  }
  return false;
}

function checkedClaims(claims, revisions, text) {
  if (!object(claims) || !Array.isArray(revisions) || hasFractionalNumberToken(text) ||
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
    const pending = loadPinned(request, (value, text) => checkedClaims(value, pin.revisions, text)).catch(error => {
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

  let heading, list;
  for (let index = 0; index < rows.length;) {
    const claim = rows[index++];
    const title = claim.group || '';
    if (heading !== title) {
      heading = title;
      if (title) details.append(el('p', title, 'claim-heading'));
      list = el('ul', undefined, 'reviewed-claims');
      details.append(list);
    }
    const item = el('li');
    item.append(claimLabel(claim.label, el));
    if (claim.item) {
      const items = el('ul');
      const key = sharedSentenceKey(claim);
      let material = claim;
      do {
        const entry = el('li', material.item);
        entry.dataset.claim = JSON.stringify(material);
        items.append(entry);
        material = rows[index];
        if (!material?.item || sharedSentenceKey(material) !== key) break;
        index++;
      } while (material);
      item.append(items);
    } else {
      item.dataset.claim = JSON.stringify(claim);
    }
    const citations = el('div', undefined, 'claim-citations');
    citations.append(citationLink(claim.source, el, link));
    if (claim.related_source) {
      citations.append(citationLink(claim.related_source, el, link, '참조 조항 '));
    }
    if (claim.source[0] !== member.notice_number && member.official_url && claim.source[5] !== member.official_url) {
      const carried = link('현행 판에 이어진 문구 · ', member.official_url);
      carried.append(el('span', `제${member.notice_number}호`, 'nowrap'), ' 해당 조항');
      citations.append(carried);
    }
    item.append(citations);
    list.append(item);
  }
}

function sharedSentenceKey({group, label, source, related_source}) {
  return JSON.stringify([group, label, source, related_source]);
}

function claimLabel(text, el) {
  const label = el('span', undefined, 'claim-label');
  for (const [index, part] of text.split(/([가-힣]\. [0-9]+\))/u).entries()) {
    label.append(index % 2 ? el('span', part, 'nowrap') : part);
  }
  return label;
}

function citationLink([notice, attachment, , table, row, url], el, link, prefix = '') {
  const anchor = link(prefix, url);
  anchor.append(el('span', `제${notice}호`, 'nowrap'), ' · ', el('span', `첨부 ${attachment}`, 'nowrap'),
    ' · ', el('span', `표 ${table}`, 'nowrap'), ' · ', el('span', `행 ${row}`, 'nowrap'));
  return anchor;
}
