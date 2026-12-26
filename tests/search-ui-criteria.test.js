const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settled, criterion } = require('./search-ui-helpers.js');

test('criterion headings allow wrapping at component boundaries without changing the title', () => {
  const { run } = page();
  const title = 'paclitaxel+carboplatin/cisplatin,gemcitabine';
  for (const pagePath of ['criteria/item.html', undefined]) {
    const record = { ...criterion, key: '[421]Beta정', title, page_path: pagePath };
    const heading = run(`criterionNode([${JSON.stringify(record)}])`).firstElementChild;
    const label = heading.firstElementChild;
    assert.equal(label.href, pagePath || `criteria/421-beta${encodeURIComponent('정')}.html`);
    assert.equal(label.textContent, title);
    assert.deepEqual(label.children.map(child => child.tagName || child),
      ['paclitaxel+', 'WBR', 'carboplatin/', 'WBR', 'cisplatin,', 'WBR', 'gemcitabine']);
  }
});

test('a stayed amendment is explained in the same words as the criterion page', () => {
  const { run } = page();
  for (const [stay, line] of require('./fixtures/stay_lines.json')) {
    assert.equal(run(`stayLine(${JSON.stringify(stay)})`), line);
    const revision = run(`revisionNode(${JSON.stringify({ ...criterion, effective_date: '20240101',
      notice_number: '2024-2', stay: { ...stay, url: 'https://www.mohw.go.kr/post' } })},true)`);
    assert.ok(revision.textContent.includes(line), revision.textContent);
    assert.ok(revision.textContent.includes('복지부 집행정지 안내'));
  }
});

test('the addendum articles of an edition are named on the card and printed whole inside', () => {
  const { run } = page();
  const addendum = ['제2조(적용례) 첫 규정\n  1. 첫 대상', '제3조(연령 적용례) 둘째 규정'];
  const revision = run(`revisionNode(${JSON.stringify({ ...criterion, effective_date: '20240101', notice_number: '2024-2', addendum })},true)`);
  const box = revision.children.find(child => child.className === 'catalog addendum');
  assert.deepEqual(box.children.map(child => child.textContent),
    ['함께 적용되는 부칙: 제2조(적용례), 제3조(연령 적용례)', ...addendum]);
});

test('criterion page addresses follow the same rule as the site build', () => {
  const { run } = page();
  for (const [key, path] of Object.entries(require('./fixtures/criterion_paths.json')))
    assert.equal(run(`criterionPath({key:${JSON.stringify(key)}})`), path, key);
});

test('HIRA links are added only for official HTTPS hosts', () => {
  const { run } = page();
  for (const [url, allowed] of [
    ['https://www.hira.or.kr/path', true],
    ['https://repository.hira.or.kr/path', true],
    ['http://www.hira.or.kr/path', false],
    ['https://www.hira.or.kr.example.invalid/', false],
    ['https://www.hira.or.kr@elsewhere.invalid/', false],
    ['mailto:review@example.invalid', false],
  ]) {
    const revision = run(`revisionNode({hira_url:${JSON.stringify(url)},effective_date:'20260101',notice_number:'2026-1',action:'기준'},true)`);
    assert.equal(revision.children[1].textContent, '건강보험심사평가원 보험인정기준');
    assert.equal(revision.children[1].children.some(child => child.tagName === 'A'), allowed, url);
  }
});

test('a real query displays criteria while documents are still downloading', async () => {
  const { calls, run } = page('?q=20260101', url => {
    if (url === 'documents-index.json') return new Promise(() => {});
    return [{
      key: 'a', title: '시험약', body: '본문', effective_date: '20260101',
      sequence: '1', class_header: '', notice_number: '2025-1',
    }];
  });
  await settled();
  assert.equal(run('view.criteria[0][0].title'), '시험약');
  assert.equal(run('data.documents.state'), 'loading');
  assert.deepEqual(calls.map(call => call.url), ['search-index.json', 'documents-index.json']);
});

test('phrases match within a field without crossing field boundaries', () => {
  const { run } = page();
  run(`const criteria=[searchableCriterion(${JSON.stringify(criterion)})];`);
  assert.equal(run("matching(criteria,['beta gamma']).length"), 1);
  for (const phrase of ['alpha beta', 'gamma 2026-01-01', '20260101 고시']) {
    assert.equal(run(`matching(criteria,[${JSON.stringify(phrase)}]).length`), 0, phrase);
  }
});

test('index responses during composition use only the committed query', async () => {
  let finishCriteria;
  const response = new Promise(resolve => { finishCriteria = resolve; });
  const { nodes, run, calls, urls } = page('', url => url === 'search-index.json' ? response : []);
  const input = nodes.get('#q');
  input.fire('compositionstart');
  input.value = '한글';
  input.fire('input', { isComposing: true });
  finishCriteria([]);
  await settled();
  assert.equal(run('view'), null);
  assert.deepEqual(calls.map(call => call.url), ['search-index.json']);
  assert.deepEqual(urls, []);
});

test('HIRA result links normalize the default port and preserve the official path', () => {
  const { run } = page();
  assert.equal(run("officialHiraUrl('HTTPS://WWW.HIRA.OR.KR:0443/rc/')"), 'https://www.hira.or.kr/rc/');
  for (const url of ['https://www.hira.or.kr:444/rc/', 'https://@www.hira.or.kr/',
    'https://www.hira.or.kr/\\path', 'https://www.hira.or.kr/\tpath']) {
    assert.equal(run(`officialHiraUrl(${JSON.stringify(url)})`), '', url);
  }
});

test('the primary toggle uses latest wording only for the actual latest revision', async () => {
  const latest = { ...criterion, action: '변경', effective_date: '20260201', notice_number: '2026-9', sequence: '9' };
  const earlier = { ...criterion, action: '신설' };
  const { document, run } = page('?q=20260101', url => url === 'search-index.json' ? [latest, earlier] : []);
  await settled();
  const section = document.getElementById('sec-criteria');
  assert.equal(section.className, 'block criteria single-criterion');
  const article = section.children[1];
  const revision = article.children[1], toggle = revision.children[2];
  assert.equal(revision.className, 'criterion-revision is-primary');
  assert.match(revision.firstElementChild.textContent, /2026-01-01 시행 \(신설\) 고시 제2026-1호.*최근 개정 2026-02-01 시행/);
  assert.doesNotMatch(revision.firstElementChild.textContent, /최신/);
  assert.equal(toggle.firstElementChild.firstElementChild.textContent, '일치 개정 본문 보기');
  assert.match(revision.children[1].firstElementChild.href, /admRulSeq=1$/);
  assert.ok(!toggle.open);
  toggle.open = true;
  toggle.fire('toggle');
  assert.equal(toggle.children.at(-1).textContent, criterion.body);
  const recent = run("criterionNode([data.criteria.latest.get('a')])").children[1];
  assert.equal(recent.children[2].firstElementChild.firstElementChild.textContent, '최신 기준 본문 보기');
});

test('HIRA book results show dates and official PDF links, with headings in body mode', () => {
  const { run } = page();
  const snapshot = {
    ...criterion, series: 'hira_guideline', action: '수록 기준',
    baseline_date: '20260701', end_unknown: true, partial: true, book_pages: [1455, 1456],
    hira_url: 'https://www.hira.or.kr/book.pdf#page=1463',
    body: '가. 적용 범위\n\n1. 검사방법',
  };
  const create = record => run(`revisionNode(${JSON.stringify(record)}, true, true)`);
  const links = create({ ...snapshot, link_only: true });
  assert.match(links.textContent, /2026-07-01 기준 수록, 2026-01-01 시행/);
  assert.match(links.textContent, /종료일 미확인 본문 일부만 확인/);
  assert.doesNotMatch(links.textContent, /최신|적용 범위/);
  assert.ok(!links.children.some(child => child.tagName === 'DETAILS'));
  assert.equal(links.children[1].firstElementChild.textContent, '본문: 심평원 책자 1455~1456쪽 (PDF)');
  assert.equal(create({ ...snapshot, series: 'hira_onc', link_only: true }).children[1].firstElementChild.textContent, '급여 조건: 심평원 책자 1455~1456쪽 (PDF)');
  assert.equal(links.children[1].firstElementChild.href, snapshot.hira_url);
  const changed = create({ ...snapshot, series: 'hira_onc', link_only: true, notice_label: '공고', notice_number: '2026-88', baseline_date: '20251001',
    effective_date: '20260402', notice_url: 'https://www.hira.or.kr/bbsDummy.do?brdBltNo=1' }).children[1];
  assert.match(changed.children[0].textContent, /^급여 조건: 공고 제2026-88호 원문/);
  assert.equal(changed.children.at(-1).textContent, '심평원 책자 1455~1456쪽 (2025-10-01 기준 PDF)');
  const body = create(snapshot);
  const toggle = body.children.find(child => child.tagName === 'DETAILS');
  assert.equal(toggle.firstElementChild.firstElementChild.textContent, '수록 본문 보기');
  toggle.open = true;
  toggle.fire('toggle');
  const text = toggle.children.find(child => child.tagName === 'PRE');
  assert.equal(text.textContent, snapshot.body);
  assert.deepEqual(text.querySelectorAll('.notice-clause').map(child => child.textContent), ['가.', '1.']);
});

test('a mismatched coverage digest preserves criterion results and retries the overlay independently', async () => {
  const { createHash } = require('node:crypto');
  const benefit = {...criterion, key: 'b', title: 'Alpha 기준', series: 'mohw_benefit',
    class_header: 'Ⅲ. 치료재료 › 4. 처치 및 수술료 등', sequence: '210:def'};
  const member = {item_id: 'b', revision_id: 'def', title_display: 'Alpha 정규화',
    path_display: ['치료재료', '제4장 처치 및 수술료 등'],
    kind: 'operative', valid_from: '20260101', proof: [{checked_through: '20261205'}]};
  const bytes = new TextEncoder().encode(JSON.stringify({schema_version: 1, benefit_members: [member]}));
  const pin = {content: 'coverage/phase1.json', dataset: {
    sha256: createHash('sha256').update(bytes).digest('hex'),
  }};
  let attempts = 0, finishFetch;
  const { calls, document, run } = page('?q=Alpha', url => url === 'search-index.json' ? [criterion, benefit] : [], {
    pin, controller: {paintState: node => { node.textContent = '시행 중'; }, refreshLinks() {}},
    fetch: () => new Promise(resolve => { finishFetch = resolve; attempts++; }),
  });
  const awaitCoverage = async state => {
    for (let attempt = 0; attempt < 100 && run('data.coverage.state') !== state; attempt++) {
      await new Promise(resolve => setTimeout(resolve, 5));
    }
    assert.equal(run('data.coverage.state'), state);
  };
  await settled();
  assert.equal(run('data.criteria.state'), 'ready');
  assert.equal(run('view.criteria.length'), 2);
  finishFetch({ok: true, arrayBuffer: async () => new Uint8Array([1]).buffer});
  await awaitCoverage('failed');
  assert.equal(run('view.criteria.length'), 2);
  assert.match(document.getElementById('sec-criteria').textContent, /Alpha 기준/);
  const section = document.getElementById('sec-criteria');
  const drugCard = section.children.find(node => node.firstElementChild?.textContent === 'Alpha');
  const benefitCard = section.children.find(node => node.firstElementChild?.textContent === 'Alpha 기준');
  const body = card => card.children[1].children.find(node => node.tagName === 'DETAILS');
  for (const card of [drugCard, benefitCard]) {
    body(card).open = true;
    body(card).fire('toggle');
  }
  const retry = document.getElementById('recovery-coverage').children[1].children.at(-1);
  retry.fire('click');
  body(benefitCard).firstElementChild.focus();
  finishFetch({ok: true, arrayBuffer: async () => bytes.buffer});
  await awaitCoverage('ready');
  assert.equal(attempts, 2);
  assert.equal(calls.filter(call => call.url === 'search-index.json').length, 1);
  assert.equal(document.getElementById('sec-criteria'), section);
  assert.ok(section.children.includes(drugCard));
  assert.equal(body(drugCard).open, true);
  const updatedCard = section.children.find(node => node.firstElementChild?.textContent === 'Alpha 정규화');
  assert.equal(body(updatedCard).open, true);
  assert.equal(document.activeElement, body(updatedCard).firstElementChild);
  const results = section.textContent;
  assert.match(results, /Alpha 정규화.*시행 중.*치료재료 › 제4장 처치 및 수술료 등/s);
  assert.equal(document.getElementById('recovery-coverage'), null);
  assert.equal(run("matching(data.criteria.rows,['제4장 처치 및 수술료 등']).length"), 1);
  assert.equal(run("matching(data.criteria.rows,['4. 처치 및 수술료 등']).length"), 1);
});


test('canonical chapter phrases match and rank as classifications alongside original paths', () => {
  const { run } = page();
  const chapter = '제4장 처치 및 수술료 등';
  const original = '4. 처치 및 수술료 등';
  const rows = [
    {...criterion, key: 'class', class_header: original, classDisplay: `치료재료 › ${chapter}`},
    {...criterion, key: 'body', effective_date: '20260201', body: chapter},
    {...criterion, key: 'title', title: chapter, effective_date: '20251201'},
  ];
  run(`const chapterRows=${JSON.stringify(rows)}.map(searchableCriterion);`);
  const keys = term => JSON.parse(run(`JSON.stringify(groupCriteria(
    matching(chapterRows,[${JSON.stringify(term)}]),[${JSON.stringify(term)}]).map(group=>group[0].key))`));
  assert.deepEqual(keys(chapter), ['title', 'class', 'body']);
  assert.deepEqual(keys(original), ['class']);
});


test('a classification search keeps the empty result provisional through failure and retry', async () => {
  const { createHash } = require('node:crypto');
  const chapter = '제4장 처치 및 수술료 등';
  const benefit = {...criterion, key: 'b', series: 'mohw_benefit', sequence: '210:def',
    class_header: 'Ⅲ. 치료재료 › 4. 처치 및 수술료 등'};
  const member = {item_id: 'b', revision_id: 'def', title_display: benefit.title,
    path_display: ['치료재료', chapter], kind: 'operative', proof: []};
  const bytes = new TextEncoder().encode(JSON.stringify({schema_version: 1, benefit_members: [member]}));
  const pin = {content: 'coverage/phase1.json', dataset: {sha256: createHash('sha256').update(bytes).digest('hex')}};
  let finish;
  const { nodes, document, run } = page('?q='+encodeURIComponent(chapter),
    url=>url==='search-index.json'?[benefit]:url.startsWith('mfds/grams/')?{build:'current',grams:{}}:[], {
      pin, useDateController: true, fetch: () => new Promise(resolve => { finish = resolve; }),
    });
  const status = nodes.get('#status');
  await settled();
  assert.equal(run('data.documents.state'), 'ready');
  assert.match(status.textContent, /수록 범위 자료를 불러오는 중/);
  assert.doesNotMatch(status.textContent, /결과 없음/);
  finish({ok: false});
  await settled();
  assert.match(status.textContent, /현재 불러온 검색 자료에서 일치 결과 없음/);
  const retry = document.getElementById('recovery-coverage').children[1].children.at(-1);
  retry.fire('click');
  assert.doesNotMatch(status.textContent, /결과 없음/);
  finish({ok: true, arrayBuffer: async () => bytes.buffer});
  for(let i=0;i<50&&run('data.coverage.state')!=='ready';i++){
    await new Promise(resolve=>setTimeout(resolve,5));
  }
  assert.equal(run('view.criteria[0][0].key'), 'b');
  assert.doesNotMatch(status.textContent, /결과 없음/);
});

test('a delayed overlay keeps open legacy cards, pagination, and focused results', async () => {
  const { createHash } = require('node:crypto');
  const rows = Array.from({length: 110}, (_, index) => ({
    ...criterion, key: String(index), title: `Alpha ${String(index).padStart(3,'0')}`,
  }));
  const benefit = {...criterion, key:'benefit', title:' 다른 기준 ', series:'mohw_benefit',sequence:'210:def'};
  const member = {item_id:'benefit',revision_id:'def',title_display:'Alpha',path_display:['치료재료'],
    kind:'operative',proof:[]};
  const bytes = new TextEncoder().encode(JSON.stringify({schema_version:1,benefit_members:[member]}));
  const pin = {content:'coverage/phase1.json',dataset:{sha256:createHash('sha256').update(bytes).digest('hex')}};
  let finish;
  const { document, nodes, run } = page('?q=Alpha',
    url=>url==='search-index.json'?[...rows,benefit]:[],{
      pin,useDateController:true,fetch:()=>new Promise(resolve=>{finish=resolve}),
    });
  await settled();
  const section = document.getElementById('sec-criteria');
  assert.match(nodes.get('#result-counts').textContent, /110개.*현재 검색 자료/);
  const more = section.children.at(-1);
  more.fire('click');
  const card = section.children[51];
  const details = card.children[1].children.find(node=>node.tagName==='DETAILS');
  details.open = true;
  details.fire('toggle');
  details.firstElementChild.focus();
  finish({ok:true,arrayBuffer:async()=>bytes.buffer});
  for (let i=0;i<50&&run('data.coverage.state')!=='ready';i++) {
    await new Promise(resolve=>setTimeout(resolve,5));
  }
  assert.equal(document.getElementById('sec-criteria'),section);
  assert.equal(section.children[52],card);
  assert.equal(details.open,true);
  assert.equal(document.activeElement,details.firstElementChild);
  assert.equal(more.textContent,'남은 급여기준 11개 더 보기');
  assert.equal(nodes.get('#result-counts').textContent,'급여기준 111개');
});

test('the empty-state scope href carries date and query before navigation', async () => {
  const {createHash} = require('node:crypto');
  const bytes = new TextEncoder().encode(JSON.stringify({schema_version: 1, benefit_members: [], sources: []}));
  const pin = {content: 'coverage/phase1.json', dataset: {sha256: createHash('sha256').update(bytes).digest('hex')}};
  const {nodes, run} = page('?q=Alpha&date=20260102', url =>
    url.startsWith('mfds/grams/') ? {build: 'current', grams: {}} : [], {
      pin, useDateController: true,
      fetch: async () => ({ok: true, arrayBuffer: async () => bytes.buffer}),
    });
  const status = nodes.get('#status');
  for (let attempt = 0; attempt < 50 && !status.querySelector(':scope>.empty'); attempt++) {
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  const empty = status.querySelector(':scope>.empty');
  const link = empty.children[2].firstElementChild;
  assert.equal(link.href, 'https://test.invalid/coverage/index.html?date=20260102&q=Alpha');
  run("location.search='?q=Alpha&date=20260103'; coverageDates.refreshLinks()");
  assert.equal(link.href, 'https://test.invalid/coverage/index.html?date=20260103&q=Alpha');
});

test('criterion history hrefs carry date and query before navigation, including after pagination', async () => {
  const rows = Array.from({length: 55}, (_, index) => ({
    ...criterion,key:String(index),page_path:`criteria/${index}.html`,
  }));
  const pin = {content:'coverage/phase1.json',dataset:{}};
  const { document, nodes, run } = page('?q=Alpha&date=20260101',
    url=>url==='search-index.json'?rows:[],{
      pin,useDateController:true,fetch:()=>new Promise(()=>{}),
    });
  await settled();
  const section = document.getElementById('sec-criteria');
  const link = card=>card.firstElementChild.firstElementChild;
  const first = link(section.children[1]);
  assert.equal(first.dataset.coverageLink,'');
  assert.equal(new URL(first.href).search,'?date=20260101&q=Alpha');
  section.children.at(-1).fire('click');
  const later = link(section.children[51]);
  assert.equal(new URL(later.href).search,'?date=20260101&q=Alpha');
  run("location.search='?date=20260102&q=Alpha'; coverageDates.refreshLinks()");
  assert.equal(new URL(later.href).search,'?date=20260102&q=Alpha');
  const input = nodes.get('#q');
  input.value = 'alpha';
  input.fire('input');
  assert.equal(new URL(first.href).search,'?date=20260102&q=alpha');
  run("location.search='?q=alpha'; coverageDates.refreshLinks()");
  assert.equal(new URL(later.href).search,'?q=alpha');
});

test('pagination restores an open card displaced by the overlay while focus is elsewhere', async () => {
  const { createHash } = require('node:crypto');
  const rows = Array.from({length:55}, (_, index) => ({
    ...criterion,key:String(index),title:`Alpha ${String(index).padStart(3,'0')}`,
  }));
  const benefit = {...criterion,key:'benefit',title:'다른 기준',series:'mohw_benefit',sequence:'210:def'};
  const member = {item_id:'benefit',revision_id:'def',title_display:'Alpha',path_display:['치료재료'],
    kind:'operative',proof:[]};
  const bytes = new TextEncoder().encode(JSON.stringify({schema_version:1,benefit_members:[member]}));
  const pin = {content:'coverage/phase1.json',dataset:{sha256:createHash('sha256').update(bytes).digest('hex')}};
  let finish;
  const {document,run} = page('?q=Alpha',url=>url==='search-index.json'?[...rows,benefit]:[],{
    pin,useDateController:true,fetch:()=>new Promise(resolve=>{finish=resolve}),
  });
  await settled();
  const section = document.getElementById('sec-criteria');
  const details = card=>card.children[1].children.find(node=>node.tagName==='DETAILS');
  const displaced = section.children[50];
  const displacedTitle=displaced.firstElementChild.textContent;
  details(displaced).open = true;
  details(displaced).fire('toggle');
  const focused = section.children[1].firstElementChild;
  focused.focus();
  finish({ok:true,arrayBuffer:async()=>bytes.buffer});
  for(let i=0;i<50&&run('data.coverage.state')!=='ready';i++){
    await new Promise(resolve=>setTimeout(resolve,5));
  }
  assert.ok(document.activeElement===focused);
  assert.ok(!section.children.includes(displaced));
  section.children.at(-1).fire('click');
  const restored=[...section.children].find(card=>card.firstElementChild?.textContent===displacedTitle);
  assert.ok(restored);
  assert.equal(details(restored).open,true);
});

test('in-force switch removes unsupported criterion cards from the rendered results', async () => {
  const { createHash } = require('node:crypto');
  const rows = [criterion, {...criterion, key: 'b', title: 'Alpha history'}];
  const bytes = new TextEncoder().encode(JSON.stringify({schema_version: 1, benefit_members: [], date_members: [
    {item_id: 'a', revision_id: '1', kind: 'operative', valid_from: '20260101',
      proof: [{checked_through: '20261231'}]},
  ]}));
  const pin = {content: 'coverage/phase1.json', dataset: {sha256: createHash('sha256').update(bytes).digest('hex')}};
  let enabled = false, update, day = '20260102';
  const { document, run } = page('?q=Alpha', url => url === 'search-index.json' ? rows : [], {
    pin, fetch: async () => ({ok: true, arrayBuffer: async () => bytes.buffer}),
    controller: {current: () => day, inForceOnly: () => enabled,
      onChange: callback => {update = callback}, paintState() {}, refreshLinks() {}},
  }, {filters: true});
  for(let attempt=0;attempt<3000&&run('data.coverage.state')==='loading';attempt++)await settled();
  assert.equal(run('data.coverage.state'), 'ready');
  assert.match(document.getElementById('sec-criteria').textContent, /Alpha history/);
  enabled = true;
  update(day);
  assert.equal(run('view.criteria.length'), 1);
  assert.doesNotMatch(document.getElementById('sec-criteria').textContent, /Alpha history/);
  day = '20100101';
  update(day);
  assert.equal(document.getElementById('sec-criteria'), null);
});

test('after the last check the care-date filter keeps what was in force at that check', async () => {
  const coverage = require('../drug_criteria/site/assets/coverage-date.js');
  const row = {...criterion, series:'hira_onc', title:'Alpha regimen', link_only:true,
    notice_checked_through:'20261207', notice_earlier_unknown:true, notice_intervals:[['20260101',null]]};
  const ended = {...row, key:'ended', sequence:'ended:1', title:'Alpha ended regimen', notice_intervals:[['20260101','20260601']]};
  let day = '20261207', enabled = true, update;
  const controller = {current:() => day, inForceOnly:() => enabled, onChange:callback => {update=callback},
    paintState:node => {node.textContent=coverage.state(coverage.noticeMember(row),day)},refreshLinks() {}};
  const {document,run} = page('?q=Alpha', url => url==='search-index.json'?[row,ended]:[], {controller}, {filters:true});
  await settled();
  assert.equal(run('view.criteria.length'),1);
  assert.match(document.getElementById('sec-criteria').textContent,/시행 중/);
  day = '20261208';
  update(day);
  assert.equal(run('view.criteria.length'),1);
  assert.doesNotMatch(document.getElementById('sec-criteria').textContent,/ended/);
  day = '20251231';
  update(day);
  assert.equal(run('view.criteria.length'),0);
  day = '20261208';
  enabled = false;
  update(day);
  assert.match(document.getElementById('sec-criteria').textContent,/해당일 확인 불가/);
});

async function datedCriteriaPage(query, day, rows, dates) {
  const {createHash} = require('node:crypto');
  const dateMembers = rows.map((row, index) => ({
    item_id: row.key, revision_id: row.sequence, kind: 'operative',
    valid_from: dates[index][0], valid_to: dates[index][1],
    proof: [{checked_through: '20261208'}],
  }));
  const bytes = new TextEncoder().encode(JSON.stringify({schema_version: 1, benefit_members: [], date_members: dateMembers}));
  const pin = {content: 'coverage/phase1.json', dataset: {sha256: createHash('sha256').update(bytes).digest('hex')}};
  const params = new URLSearchParams({q: query, date: day, in_force: '1'});
  const result = page(`?${params}`, url => url === 'search-index.json' ? rows : [], {
    pin, fetch: async () => ({ok: true, arrayBuffer: async () => bytes.buffer}),
    controller: {current: () => day, inForceOnly: () => true, paintState() {}, refreshLinks() {}},
  }, {filters: true});
  for (let attempt = 0; attempt < 100 && result.run('data.coverage.state') !== 'ready'; attempt++) {
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  assert.equal(result.run('data.coverage.state'), 'ready');
  return result;
}

test('a dated citing edition labels the code mention and an issued notice number is exact', async () => {
  const edition = (key, sequence, date, notice, codes) => ({
    ...criterion, key, sequence, effective_date: date, notice_number: notice, cited_codes: codes,
  });
  const rows = [
    edition('Dupilumab', '1', '20250301', '2025-34', ['2025-34']),
    edition('Dupilumab', '2', '20260101', '2025-224', ['2025-224', '가25']),
    edition('Tocilizumab', '3', '20240101', '2023-296', ['2023-296']),
    edition('Tocilizumab', '4', '20260401', '2026-69', ['2026-69']),
  ];
  const dates = [['20250301', '20260101'], ['20260101', null],
    ['20240101', '20260401'], ['20260401', null]];
  for (const [query, day] of [['가25', '20250501'], ['2026-69', '20240101']]) {
    const {run} = await datedCriteriaPage(query, day, rows, dates);
    assert.equal(run("view.criteria.filter(group=>group.tier==='exact_code').length"), 0, `${query} on ${day}`);
  }
  const {run, document} = await datedCriteriaPage('가25', '20260101', rows, dates);
  assert.equal(run('view.criteria[0].tier'), 'whole_phrase');
  assert.equal(run('view.criteria[0][0].notice_number'), '2025-224');
  assert.match(document.getElementById('sec-criteria').textContent, /2025-224/);
  assert.match(document.getElementById('sec-criteria').textContent, /본문에서 코드 언급/);
  const notice=await datedCriteriaPage('2025-224', '20260101', rows, dates);
  assert.equal(notice.run('view.criteria[0].tier'), 'exact_code');
});

test('search uses all nine verified start exceptions in place of the default notice date', async () => {
  const groups = [
    ['20191201', '20191205', '2019-252', ['Methylphenidate ER', 'Methylphenidate IR', 'Atomoxetine',
      'Clonidine', 'Somatropin ER', 'Somatropin']],
    ['20200501', '20200508', '2020-79', ['액제형 철분제제', '철분주사제']],
    ['20240601', '20250101', '2024-100', ['GnRH agonist']],
  ];
  for (const [defaultDay, startDay, notice, titles] of groups) {
    const rows = titles.map((title, index) => ({...criterion, key: title, title, sequence: String(index),
      effective_date: defaultDay, notice_number: notice}));
    const dates = titles.map(() => [startDay, null]);
    const asQuery = day => day.replace(/^(....)(..)(..)$/, '$1-$2-$3');
    const corrected = await datedCriteriaPage(asQuery(startDay), startDay, rows, dates);
    assert.equal(corrected.run('view.criteria.length'), titles.length, notice);
    const fallback = await datedCriteriaPage(asQuery(defaultDay), startDay, rows, dates);
    assert.equal(fallback.run('view.criteria.length'), 0, notice);
  }
});

test('the dated representative heading has no badge from an ended body match',()=>{
  const {run}=page();
  const article=run(`(()=>{
    const active={${JSON.stringify(criterion).slice(1,-1)},title:'현행 기준',body:'다른 시술',sequence:'active'};
    const old={...active,title:'이전 기준',body:'티눈제거술의 조건',sequence:'old',valid_to:'20220701'};
    const items=Object.assign([active,old],{representative:active,matched:old,tier:'whole_phrase',matchType:'본문 문구 일치'});
    view={query:'티눈제거술'};
    return criterionNode(items);
  })()`);
  assert.equal(article.firstElementChild.textContent,'현행 기준');
  assert.match(article.textContent,/입력한 말은 .+ 개정에 나옵니다 \(.*2022-07-01 종료\)/);
  const excerpt=article.children.find(node=>node.className==='document-match');
  assert.ok(article.children.findIndex(node=>node.className==='meta evidence-summary')<article.children.indexOf(excerpt));
  assert.equal(excerpt.children.find(node=>node.tagName==='MARK').textContent,'티눈제거술');
});

test('typing, composing and pasting derive oncology filters before Enter owns the chips',async()=>{
  const {run,nodes}=page('',()=>[],{controller:{current:()=> '20261206',select(){},refreshLinks(){}}},{filters:true});
  await settled();
  const q=nodes.get('#q'),host=nodes.get('#search-filters'),selected=host.children[2];
  for(const value of ['carboplatin 소세포폐암 1차','carboplatin 소세포폐암 1차 이상']){
    q.value=value;q.fire('input');
    assert.equal(q.value,value);
    assert.equal(run('activeFilters.line'),value.endsWith('이상')?'1차 이상':'1차');
    assert.equal(run('Object.keys(ownedFilters).length'),0);
  }
  q.fire('compositionstart'); q.value='carboplatin 소세포폐암 1차';
  q.fire('input',{isComposing:true});
  assert.equal(run('activeFilters.line'),'1차 이상');
  q.fire('compositionend');
  assert.equal(run('activeFilters.line'),'1차');
  q.value='carboplatin 소세포폐암 1차 이상';q.fire('input',{inputType:'insertFromPaste'});
  q.fire('keydown',{key:'Enter'});
  assert.equal(q.value,'carboplatin');
  assert.equal(run('ownedFilters.line'),'1차 이상');
  selected.children.find(node=>node.textContent==='1차 이상 ×').fire('click');
  q.fire('keydown',{key:'Enter'});
  assert.equal(run('activeFilters.line'),undefined);
  assert.equal(run('activeFilters.cancer'),'소세포폐암');
  const area=host.children[1].children[0].children[0].children[1];
  area.value='행위';area.fire('change');
  q.value='자658';q.fire('input',{inputType:'insertFromPaste'});
  assert.deepEqual(JSON.parse(run('JSON.stringify(activeFilters)')),{area:'행위'});
});

test('removing a committed facet-only chip removes its source words before the next commit',async()=>{
  const {run,nodes}=page('',()=>[],{controller:{current:()=> '20261206',select(){},refreshLinks(){}}},{filters:true});
  await settled();
  const q=nodes.get('#q');
  q.value='소세포폐암 1차';q.fire('input');q.fire('keydown',{key:'Enter'});
  assert.equal(run('effectiveSearchTerms(queryTerms()).length'),0);
  nodes.get('#search-filters').children[2].children.find(node=>node.textContent==='1차 ×').fire('click');
  assert.equal(q.value,'소세포폐암');
  assert.equal(run('effectiveSearchTerms(queryTerms()).length'),0);
  q.fire('keydown',{key:'Enter'});
  assert.deepEqual(JSON.parse(run('JSON.stringify(activeFilters)')),{cancer:'소세포폐암'});
});

test('coverage failure after criteria still starts document-only search and supports retry',async()=>{
  const {createHash}=require('node:crypto');
  const bytes=new TextEncoder().encode(JSON.stringify({schema_version:1,sources:[],benefit_members:[]}));
  const hold=[];
  const coverage={pin:{content:'coverage/phase1.json',dataset:{sha256:createHash('sha256').update(bytes).digest('hex')}},
    fetch:()=>new Promise(resolve=>hold.push(resolve)),controller:{current:()=>'',refreshLinks(){}}};
  const article={key:'notice',role:'notice',title:'공식 문서',body:'torsades 설명',sequence:'100',
    effective_date:'20260101',notice_number:'2026-1',ordinal:1};
  const {run,calls}=page('?q=torsades',url=>url==='documents-index.json'?[article]:[],coverage,
    {filters:true,stage4b:{pinned:()=>({})}});
  run("showStage4b=current=>{current.stage4bState='ready'}");
  await settled();
  assert.equal(run("data.criteria.state"),'ready');
  assert.equal(calls.some(call=>call.url==='documents-index.json'),false);
  hold.shift()({ok:false,status:503});
  for(let count=0;count<50&&run("data.documents.state")!=='ready';count++)
    await new Promise(resolve=>setTimeout(resolve,2));
  assert.equal(run("data.coverage.state"),'failed');
  assert.equal(run("view.documents[0]?.key"),'notice');
  const retry=run("loadCoverage()");
  hold.shift()({ok:true,arrayBuffer:async()=>bytes});
  await retry;
  assert.equal(run("data.coverage.state"),'ready');
  assert.equal(calls.filter(call=>call.url==='documents-index.json').length,1);
});

test("TAVI evidence stays unloaded until requested and groups each carried citation",async()=>{
  const {run,calls}=page("",()=>[],{controller:{current:()=>"20260706",paintState(){}}});
  const {details,member,facts,pin}=run(`(()=>{
    const url="https://www.law.go.kr/admRulInfoP.do?admRulSeq=1";
    const facts=[
      ["copay","child_service","본인부담률 80%","2026-144"],
      ["age_minimum","age_branch","만 80세 이상","2026-144"],
      ["sts_above","sts_branch","STS 8% 초과","2026-144"],
      ["team_reference","team_branch_excluding_ma5","팀 동의 · 마. 5) 제외","2026-144"],
      ["frequency","first_procedure","최초 시술 1회","2025-23"],
      ["quantity","protection_device","각 1개 · 해당 행위의 본인부담률을 적용함.","2025-23","방어기구"],
      ["quantity","guide_wire","각 1개 · 해당 행위의 본인부담률을 적용함.","2025-23","가이드와이어"],
      ["copay","new_scope","새 범위","2026-144"],
    ].map(([kind,scope,label,notice,item],i)=>({kind,scope,label,...(item ? {item} : {}),
      group:i===0?"행위 본인부담률":i<4?"급여대상 · 다음 중 하나":i<7?"인정 횟수와 별도 산정":"새 분류",
      unit:null,value:null,source:[notice,1,"a".repeat(64),4,4,notice==="2026-144"?url:url+"25"]}));
    const member={revision_id:"child",kind:"operative",valid_from:"20260706",notice_number:"2026-144",
      official_url:url,proof:[{checked_through:"20261212"}]};
    const pin={sha256:"test",revisions:["child"]};
    data.coverage.reviewedClaims=pin;
    const record={title:"자658주1",key:"tavi",body:"",sequence:"1",notice_number:"2026-144",
      effective_date:"20260706",action:"변경",coverageMember:member};
    const revision=revisionNode(record,true,true);
    const details=revision.children.find(node=>node.firstElementChild?.textContent==="확인된 산정 근거");
    return {details,member,facts,pin};
  })()`);
  assert.ok(details);
  assert.equal(details.children.length,1);
  assert.ok(!calls.some(call=>call.url.includes('reviewed-claims')));
  const {renderClaims}=await import('../drug_criteria/site/assets/reviewed-claims.js');
  let callsToLoad=0;
  const load=async (request,validate)=>{
    callsToLoad++;
    assert.equal(request.content,'coverage/reviewed-claims.json');
    assert.equal(request.dataset.sha256,pin.sha256);
    const asset={child:facts};
    return validate(asset,JSON.stringify(asset));
  };
  const el=run('el'),link=run('pinnedTargetLink');
  await Promise.all([renderClaims(details,member,pin,load,el,link),
    renderClaims(el('details'),member,pin,load,el,link)]);
  assert.equal(callsToLoad,1);
  const lists=details.children.filter(node=>node.className==="reviewed-claims");
  assert.deepEqual(lists.map(node=>node.children.length),[1,3,2,1]);
  assert.match(details.textContent,/새 분류새 범위/);
  assert.match(details.textContent,/급여대상 · 다음 중 하나.*만 80세 이상.*STS 8% 초과.*마\. 5\) 제외/);
  const teamText = lists[1].children[2].children[0];
  assert.equal(teamText.children.find(child => child.className === 'nowrap').textContent, '마. 5)');
  const materialItems = lists[2].children[1].children[1].children;
  assert.deepEqual(materialItems.map(node => JSON.parse(node.dataset.claim).item), ['방어기구', '가이드와이어']);
  assert.equal((lists[2].textContent.match(/해당 행위의 본인부담률을 적용함/g)||[]).length,1);
  assert.equal((lists[2].textContent.match(/현행 판에 이어진 문구/g)||[]).length,2);
});

test('reviewed claim pins split on Unicode whitespace runs',async()=>{
  const {createHash}=require('node:crypto');
  const bytes=new TextEncoder().encode(JSON.stringify({schema_version:1,benefit_members:[]}));
  const {nodes,run}=page('',()=>[],{
    pin:{content:'coverage/phase1.json',dataset:{sha256:createHash('sha256').update(bytes).digest('hex')}},
    fetch:async()=>({ok:true,arrayBuffer:async()=>bytes.buffer}),
  });
  nodes.set('meta[name="reviewed-claims"]',{dataset:{sha256:'claims',revisions:'  first\t \u00a0second\u0085third  '}});
  await run('fetchCoverage().then(useCoverage)');
  assert.deepEqual(JSON.parse(run('JSON.stringify(data.coverage.reviewedClaims.revisions)')),['first','second','third']);
});

test('the pinned claims fetch rejects malformed UTF-8 after a matching digest',async()=>{
  const {createHash}=require('node:crypto');
  const bytes=Uint8Array.from(Buffer.concat([Buffer.from('{"label":"'),Buffer.from([255]),Buffer.from('"}')]));
  const pin={content:'coverage/reviewed-claims.json',dataset:{sha256:createHash('sha256').update(bytes).digest('hex')}};
  const {run}=page('',()=>[],{},{lookup:{pin,fetch:async()=>({ok:true,arrayBuffer:async()=>bytes.buffer})}});
  await assert.rejects(run('loadPinned({content:lookupPin.content,dataset:lookupPin.dataset}, value=>value)'),
    /encoded data|encoding|UTF-8/i);
});

test('reviewed-claims renderer rejects invalid digest-matching fields, inventories and number tokens',async()=>{
  const {createHash}=require('node:crypto');
  const {renderClaims}=await import('../drug_criteria/site/assets/reviewed-claims.js');
  const {run}=page();
  const el=run('el');
  const link=run('pinnedTargetLink');
  const revision='f9f0963e3b28811d';
  const valid={kind:'copay',scope:'child_service',value:80,unit:'%',label:'행위 본인부담률 80%',
    source:['2026-144',1,'a'.repeat(64),4,4,'https://www.law.go.kr/admRulInfoP.do?admRulSeq=1']};
  const validBytes=JSON.stringify({[revision]:[valid]});
  const invalidAssets=[
    [JSON.stringify({[revision]:[valid,{...valid,unexpected_field:'test'}]}),[revision]],
    [JSON.stringify({other:[valid]}),[revision]],
    [validBytes,[revision,revision]],
    [validBytes.replace('"value":80','"value":80.0'),[revision]],
    [validBytes.replace('"value":80','"value":8e1'),[revision]],
    [validBytes.replace('"2026-144",1','"2026-144",1.0'),[revision]],
  ];
  for(const [bytes,revisions] of invalidAssets){
    const sha256=createHash('sha256').update(bytes).digest('hex');
    const host=el('details');
    await assert.rejects(renderClaims(host,{revision_id:revision},{sha256,revisions},async (pin,validate)=>{
      assert.equal(createHash('sha256').update(bytes).digest('hex'),pin.dataset.sha256);
      return validate(JSON.parse(bytes),bytes);
    },el,link), /개정 목록 또는 필드/);
    assert.equal(host.children.length,0);
  }
});

test('reviewed renderer import retries a failed module URL',async()=>{
  const {run}=page();
  const urls=[], module={};
  const load=run('reviewedClaimLoader')('hash',async url=>{
    urls.push(url);
    if(urls.length===1)throw new Error('transient');
    return module;
  });
  await assert.rejects(load(),/transient/);
  assert.equal(await load(),module);
  assert.equal(await load(),module);
  assert.deepEqual(urls,['./coverage/reviewed-claims.js?v=hash','./coverage/reviewed-claims.js?v=hash&retry=1']);
});

test('reviewed disclosure retries a failed load and defers late content until reopened',async()=>{
  const {run}=page();
  const render=run('reviewedClaimDisclosure'),reveal=run('revealDetails'),el=run('el');
  let calls=0,resolve;
  const details=render(async content=>{
    if(++calls===1)throw new Error('transient');
    await new Promise(done=>{resolve=done;});
    content.append(el('p','검토한 근거'));
  });
  await reveal(details);
  assert.equal(details.dataset.claimLoad,'failed');
  details.open=false;
  const pending=reveal(details);
  assert.equal(details.dataset.claimLoad,undefined);
  details.open=false;
  resolve();
  await pending;
  assert.equal(details.children.length,1);
  await reveal(details);
  assert.equal(calls,2);
  assert.match(details.textContent,/검토한 근거/);
});


test('HIRA criterion source links carry the checked-through proof for the revision',()=>{
  const {run}=page('',()=>[],{controller:{current:()=> '20261206',paintState(){}}});
  const proof=[{checked_through:'20261210'}];
  for(const branch of [
    {hira_url:'https://www.hira.or.kr/rc/insu/insuadtcrtr/InsuAdtCrtrPopup.do'},
    {hira_url:'https://www.hira.or.kr/ebooksc/2026/guide.pdf#page=12',book_pages:[12,12],link_only:true},
    {hira_url:'https://www.hira.or.kr/ebooksc/2026/guide.pdf#page=12',book_pages:[12,12],link_only:true,
      notice_url:'https://www.hira.or.kr/bbsDummy.do?brdBltNo=1'},
  ]){
    const record={...criterion,...branch,coverageMember:{kind:'snapshot',proof}};
    const revision=run('revisionNode('+JSON.stringify(record)+',true)');
    const source=revision.children.find(node=>node.className==='meta revision-source');
    const official=source.firstElementChild;
    assert.equal(official.href,branch.notice_url||branch.hira_url);
    assert.deepEqual(JSON.parse(official.dataset.proof),proof);
  }
});

test('an arriving code history assignment refreshes the existing card without a tier change',async()=>{
  const record={...criterion,title:'자658 시험 기준',cited_codes:['자658']};
  const {run,document}=await datedCriteriaPage('자658','20260706',[record],[['20260101',null]]);
  const section=document.getElementById('sec-criteria');
  const first=section.children[1];
  assert.equal(first.dataset.tier,'whole_phrase');
  assert.equal(first.dataset.matchType,'본문에서 코드 언급');
  assert.match(first.firstElementChild.textContent,/본문에서 코드 언급/);
  run("view.assignmentDay='20260706';view.assignments=new Map();view.navigational=new Map([['a','1']]);"+
    "view.routeEvidence=new Map([['1',{locator:[{locator:{new:{table:4,rows:[7,7]}}}],notice:'2026-144',path:'criteria/a.html?date=20260706#revision-1'}]]);updateCriteria()");
  const current=section.children[1];
  assert.equal(current.dataset.tier,'whole_phrase');
  assert.equal(current.dataset.matchType,'코드 이력 일치');
  assert.doesNotMatch(current.firstElementChild.textContent,/본문에서 코드 언급/);
  assert.match(current.textContent,/코드 이력 일치/);
  const evidence=current.children.find(node=>node.textContent.includes('코드 연결 근거'));
  assert.match(evidence.textContent,/제2026-144호 표 4 행 7/);
  assert.equal(evidence.firstElementChild.href,'criteria/a.html?date=20260706#revision-1');
});

test('changing the consultation date refreshes the conversion headline and official link',async()=>{
  let day='20261206',change;
  const controller={current:()=>day,inForceOnly:()=>false,onChange:handler=>{change=handler},refreshLinks(){}};
  const {document,run,nodes}=page('',()=>[],{controller},{
    filters:true,stage4b:{},
  });
  run("stage4bSite.manifest=async()=>({exact:{},compound_references:[]})");
  await settled();
  run('data.coverage.sources=[{id:"38049",status:"not_collected"}]');
  const q=nodes.get('#q');q.value='환산지수';q.fire('input');q.fire('keydown',{key:'Enter'});
  await settled();
  const section=()=>document.getElementById('sec-stage4b-scope');
  assert.match(section().textContent,/2026년 환산지수는 이 사이트에 미수록/);
  assert.match(section().children[1].href,/admRulSeq=2100000268180$/);
  day='20270101';change(day);
  for(let attempt=0;attempt<30&&run("view.stage4bState")==='pending';attempt++){
    await new Promise(resolve=>setTimeout(resolve,5));
  }
  assert.match(section().textContent,/2027년 환산지수는 이 사이트에 미수록/);
  assert.match(section().children[1].textContent,/개정 이력/);
  assert.match(section().children[1].href,/admRulId=38049/);
  assert.equal(run('view.stage4bState'),'ready');
});

for(const mobile of [false,true])test('an area edit does not commit live oncology filters on '+(mobile?'mobile':'desktop'),async()=>{
  const {run,nodes}=page('',()=>[],{controller:{current:()=> '20251001',select(){},refreshLinks(){}}},{filters:true,mobile});
  await settled();
  const q=nodes.get('#q'),host=nodes.get('#search-filters');
  q.value='carboplatin 소세포폐암 1차 이상';q.fire('input');
  run('render()');
  if(mobile)host.children[0].fire('click');
  const [area,,cancer,line]=host.children[1].children[0].children.map(field=>field.children[1]);
  assert.equal(cancer.value,'소세포폐암');
  assert.equal(line.value,'1차 이상');
  area.value='행위';area.fire('change');
  if(mobile)host.children[1].children[1].fire('click');
  assert.equal(q.value,'carboplatin 소세포폐암 1차 이상');
  assert.equal(run('Object.keys(manualFilters).join(",")'),'area');
  q.value='자658';q.fire('input');
  assert.deepEqual(JSON.parse(run('JSON.stringify(activeFilters)')),{area:'행위'});
});

test('the heading counts criteria with a revision in force that day, whichever revision matched',async()=>{
  const {run,nodes}=page('?q=티눈제거술',()=>[]);
  await settled();
  run(`(()=>{
    const day=coverageDates?.current?.(), current={key:'a'}, other={key:'b'}, old={key:'b'}, ended={key:'c'};
    careStates.set(current,{day,state:'시행 중'});
    careStates.set(other,{day,state:'시행 중'});
    careStates.set(old,{day,state:'종료'});
    careStates.set(ended,{day,state:'종료'});
    view.criteria=[
      Object.assign([current],{tier:'whole_phrase',matched:current}),
      Object.assign([other,old],{tier:'whole_phrase',matched:old}),
      Object.assign([ended],{tier:'whole_phrase',matched:ended}),
    ];
    root.append(Object.assign(el('section'),{id:'sec-criteria'}));
    document.getElementById('sec-criteria').append(el('h2'));
    renderStatus();
  })()`);
  const links=nodes.get('#result-counts').children.filter(node=>node.href==='#sec-criteria');
  assert.equal(links.length,1);
  assert.equal(links[0].textContent,'급여기준 3개');
  assert.equal(run("document.getElementById('sec-criteria').firstElementChild.textContent"),'급여기준 3개 (진료일에 시행 중 2개)');
});

test('a late procedure lookup refreshes the exact route without changing the input',async()=>{
  const controller={current:()=>'20261220',inForceOnly:()=>false,onChange(){},refreshLinks(){}};
  const {run,nodes}=page('',()=>[],{controller},{filters:true,stage4b:{}});
  const requests=run(`const routesSeen=[];
    stage4bSite.manifest=async()=>({exact:{},compound_references:[]});
    Stage4b.resolve=async(site,manifest,text)=>{routesSeen.push(text);return []};
    routesSeen`);
  await settled();
  const q=nodes.get('#q');
  q.value='Removal of Pressure Corn';
  q.fire('input');
  q.fire('keydown',{key:'Enter'});
  await settled();
  assert.equal(requests.at(-1),'removal of pressure corn');
  const raw=require('./fixtures/lookup_tiers.json').lookup;
  const lookup={...raw,procedure_names:[[q.value,'티눈제거술']]};
  run(`data.lookup.value=SearchCore.checkedLookup(${JSON.stringify(lookup)});updateCriteria()`);
  await settled();
  assert.equal(requests.at(-1),'티눈제거술');
  assert.equal(q.value,'Removal of Pressure Corn');
});

test('a name followed by 급여기준 searches every lane by the name and keeps the typed text',()=>{
  const {run,nodes}=page();
  const q=nodes.get('#q');
  for(const [typed,term] of [['키트루다100mg 급여기준','키트루다100mg'],['키트루다 급여','키트루다'],['비급여 기준','비급여 기준']]){
    q.value=typed;q.fire('input');
    assert.equal(run('queryTerms().join()'),term);
    assert.equal(q.value,typed);
  }
});

test('a body match states its match type once, in the heading label',()=>{
  const {run}=page();
  const summary=type=>run(`(()=>{
    const row={${JSON.stringify(criterion).slice(1,-1)}};
    view={query:'beta'};
    const article=criterionNode(Object.assign([row],{representative:row,matched:row,tier:'whole_phrase',matchType:${JSON.stringify(type)}}));
    return [article.firstElementChild.textContent,article.children.find(node=>node.className==='meta evidence-summary')?.textContent];
  })()`);
  const [heading,evidence]=summary('본문 문구 일치');
  assert.match(heading,/본문에서 언급/);
  assert.equal(evidence,undefined);
  assert.equal(summary('제목 문구 일치')[1],undefined);
  assert.equal(summary('제목 일치')[1],'제목 일치');
});

test('a criterion without linked permits offers its ingredient search unless that is the query',async()=>{
  const {run,nodes,element}=page();
  nodes.set('meta[name="permit-labels"]',element('meta'));
  run('drugCardLinks={a:{unlinked:true}}');
  const draw=query=>run('(query,record,article)=>{view={query};appendPermitLabel(article,record);return article}')(
    query,{...criterion,series:'hira_drug',aliases:'성분가\n품목나'},element('article')).textContent;
  assert.equal(draw('당뇨병용제'),'성분가 성분으로 검색');
  assert.equal(draw('성분가'),'');
  // Before the link file arrives the card keeps a place for it and says nothing.
  run("drugCardLinks=undefined;cardLinksRequest=undefined;view={query:'당뇨병용제'}");
  const waiting=run('(record,article)=>{appendPermitLabel(article,record);return article}')(
    {...criterion,series:'hira_drug',aliases:'성분가\n품목나'},element('article'));
  assert.equal(waiting.textContent,'');
  await settled();
  assert.equal(waiting.textContent,'성분가 성분으로 검색');
});

test('failed drug links are reported, and a retry fills the cards already on screen',async()=>{
  const {run,nodes,element}=page();
  nodes.set('meta[name="permit-labels"]',element('meta'));
  const pin=element('meta');pin.getAttribute=()=>'cards.json';nodes.set('meta[name="drug-card-links"]',pin);
  await settled();
  run("var offline=true;verifiedJson=async()=>{if(offline)throw new Error('offline');return {a:{unlinked:true}}};renderStatus=()=>{};view={query:'x',products:{state:'none'}}");
  const card=run('(record,article)=>{appendPermitLabel(article,record);return article}')(
    {...criterion,series:'hira_drug',aliases:'성분가'},element('article'));
  await settled();
  const failures=()=>run("sourceFailures().filter(failure=>failure.id==='card-links')");
  assert.equal(failures().length,1);
  assert.equal(card.textContent,'');
  run('offline=false');failures()[0].retry();
  await settled();
  assert.equal(failures().length,0);
  assert.equal(card.textContent,'성분가 성분으로 검색');
});

test('a word offered under a typed cancer type and line is searched with both kept',()=>{
  const {run,nodes}=page('?q='+encodeURIComponent('비소세포폐암 1차 pembrolizumab 급여'),()=>[],{},{filters:true});
  run("activeFilters={area:'약제',cancer:'비소세포폐암',line:'1차'};manualFilters={area:'약제'};ownedFilters={}");
  const chip=run("wordsNode([['pembrolizumab',3]])").children.find(node=>node.tagName==='BUTTON');
  chip.fire('click',{detail:1});
  assert.equal(nodes.get('#q').value,'pembrolizumab');
  assert.deepEqual({...run('activeFilters')},{area:'약제',cancer:'비소세포폐암',line:'1차'});
});

test('separate facts are whole items without a dot between them',()=>{
  const {run}=page();
  const line=run("(...parts)=>facts(parts)")('보험코드 073100380','',null,'상한금액 1,168원 / 정');
  assert.equal(line.className,'meta facts');
  assert.equal(line.textContent,'보험코드 073100380 상한금액 1,168원 / 정');
  assert.deepEqual(line.children.filter(node=>node.tagName==='SPAN').map(node=>node.textContent),
    ['보험코드 073100380','상한금액 1,168원 / 정']);
});

const cardText = card => {
  const find = (node, name) => node.children?.flatMap(child => typeof child !== 'object' ? [] :
    [...(String(child.className).split(' ').includes(name) ? [child] : []), ...find(child, name)]) || [];
  return {whole: find(card, 'criterion-text')[0]?.textContent, start: find(card, 'text-start')[0]?.textContent,
    match: find(card, 'document-match')[0]?.textContent, summary: find(card, 'show-body')[0]?.textContent};
};

test('a criterion in force shows a short text whole and says when only the start of a long one is shown', async () => {
  const row = (key, body, more = {}) => ({...criterion, key, sequence: `${key}:1`, title: `Alpha ${key}`, body, ...more});
  const long = `Alpha 첫 조건. ${'다음 조건을 모두 만족함. '.repeat(30)}끝`;
  const rows = [row('short', '짧은 본문 전체.'), row('long', long), row('partial', '짧은 일부.', {partial: true}),
    row('ended', '끝난 기준 본문.')];
  const {document} = await datedCriteriaPage('Alpha', '20261201', rows,
    [['20260101'], ['20260101'], ['20260101'], ['20260101', '20260601']]);
  const cards = document.getElementById('sec-criteria').children.filter(node => node.tagName === 'ARTICLE');
  const shown = Object.fromEntries(cards.map(card => [card.dataset.targetId, cardText(card)]));
  assert.equal(shown.short.whole.trim(), '짧은 본문 전체.');
  assert.equal(shown.short.start, undefined);
  assert.equal(shown.long.whole, undefined);
  assert.ok(shown.long.start.endsWith(' …') && long.startsWith(shown.long.start.slice(0, -2)));
  assert.equal(shown.long.summary, '본문 전체 보기');
  assert.equal(shown.partial.whole, undefined);
  assert.match(shown.partial.start, /…$/);
  assert.equal(shown.ended, undefined);
});

test('the first result reads line by line and stops before its table', () => {
  const {run} = page(), text = `가. 첫 조건\n  나. 둘째   조건\n${'다음 조건을 모두 만족함. '.repeat(40)}`;
  const start = (record, first) => run(`textStart(${JSON.stringify(record)},${first})`);
  assert.match(start({body: text}, true), /^가\. 첫 조건\n나\. 둘째 조건\n다음/);
  assert.equal(start({body: text}, true).includes('\n'), true);
  assert.equal(start({body: text}, false).includes('\n'), false);
  const intro = '가. 다음 표에 따라 산정함.\n[표]\n', table = '평가척도 | 기준\nMADRS | 28점';
  assert.equal(start({body: intro + table, table_views: [[intro.length, intro.length + table.length, 1, []]]}, true), '가. 다음 표에 따라 산정함. …');
});

test('a passage starts at its line or at a word', () => {
  const {run} = page(), shown = body => run(`documentMatch(${JSON.stringify({body, title: ''})},['특이단어'])`).textContent;
  assert.match(shown(`가. 첫 조건을 만족함.\n나. 둘째 조건: 특이단어 환자`), /^…나\. 둘째 조건: 특이단어 환자$/);
  assert.match(shown(`${'긴 문장이 이어지는 조건 '.repeat(9)}특이단어 환자`), /^…(?:긴|문장이|이어지는|조건) .*특이단어/);
  assert.equal(shown('특이단어 환자'), '특이단어 환자');
});

test('a card found by another name says the name before its text', () => {
  const {run} = page();
  const order = matchType => run(`(()=>{
    const row={...${JSON.stringify({...criterion, aliases: '세마글루티드\n오젬픽, 위고비'})}};
    return criterionNode(Object.assign([row],{representative:row,matched:row,tier:'whole_phrase',matchType:${JSON.stringify(matchType)}}));
  })()`).children.map(node => String(node.className));
  assert.ok(order('다른 이름에 포함')[1].includes('names'));
  assert.ok(order('제목 문구 일치').findIndex(name => name.includes('names')) > 1);
});

test('a card found by its text shows the matching passage once', async () => {
  const body = `첫 조건. ${'다음 조건을 모두 만족함. '.repeat(30)}특이단어 조건.`;
  const rows = [{...criterion, key: 'long', sequence: 'long:1', title: '긴 기준', body},
    {...criterion, key: 'short', sequence: 'short:1', title: '짧은 기준', body: '특이단어 조건.'}];
  const {document} = await datedCriteriaPage('특이단어', '20261201', rows, [['20260101'], ['20260101']]);
  const [long, short] = ['long', 'short'].map(key =>
    cardText(document.getElementById('sec-criteria').children.find(node => node.dataset?.targetId === key)));
  assert.match(long.start, /^….*특이단어/);
  assert.equal(long.match, undefined);
  assert.match(short.whole, /특이단어/);
  assert.equal(short.match, undefined);
});

test('a criterion that writes only the typed product name shows that passage', async () => {
  const body = `첫 조건. ${'다음 조건을 모두 만족함. '.repeat(30)}와파린 투여 환자.`;
  const {document, run} = await datedCriteriaPage('와파린', '20261201', [{...criterion, key: 'long', sequence: 'long:1', title: '긴 기준', body}], [['20260101']]);
  run("data.hiraProducts={state:'ready',value:{aliases:{'와파린':'warfarin'},names:{},rows:[],links:{},criteria:{}}}");
  const items = "Object.assign([data.criteria.rows[0]],{matchType:'본문 문구 일치',matched:data.criteria.rows[0],tier:'lexical'})";
  assert.equal(run("criteriaMeaning(['와파린']).terms[0]"), 'warfarin');
  assert.match(cardText(run(`criterionNode(${items})`)).start, /^….*와파린 투여 환자/);
  assert.ok(document);
});

test('many regimens offer each cancer with its number and keep the order', async () => {
  const cancers = ['위암', '비소세포폐암', '비소세포폐암', '두경부암', '유방암', '자궁경부암', '비소세포폐암', '위암', '기타 항암제 병용요법', '기타 항암제 병용요법', '기타 항암제 병용요법', '기타 항암제 병용요법'];
  const rows = cancers.map((cancer, index) => ({...criterion, key: `k${index}`, sequence: `k${index}:1`, series: 'hira_onc',
    title: `Alpha ${String(index).padStart(2, '0')}`, class_header: `항암요법 › 주요 암종별 항암요법 › 1. ${cancer}`, link_only: true}));
  const {document, run, back, urls} = page('?q=Alpha', url => url === 'search-index.json' ? rows : [], {}, {filters: true});
  await settled();
  const list = document.getElementById('sec-criteria');
  const narrow = () => list.children.find(node => String(node.className).includes('narrow'));
  const buttons = () => narrow().children.filter(node => node.tagName === 'BUTTON');
  const order = () => list.children.filter(node => node.tagName === 'ARTICLE').map(node => node.dataset.targetId);
  const before = order();
  assert.deepEqual(buttons().map(node => node.textContent),
    ['비소세포폐암 3', '위암 2', '두경부암 1', '유방암 1', '암종 2개 더']);
  buttons().at(-1).fire('click');
  assert.deepEqual(buttons().map(node => node.textContent).slice(4), ['자궁경부암 1', '기타 항암제 병용요법 4']);
  buttons()[0].fire('click');
  assert.equal(run('activeFilters.cancer'), '비소세포폐암');
  assert.equal(narrow(), undefined);
  assert.deepEqual(order(), before.filter(key => ['k1', 'k2', 'k6'].includes(key)));
  back();
  assert.equal(run('location.search'), '?q=Alpha');
  assert.equal(urls.at(-1), 'reload');
});

test('a text that leaves a part out says so under it', async () => {
  const bodies = {whole: '1. 급여대상\n가. 적응증', rest: '1. 급여대상\n<이하 현행과 같음>', skipped: `가. <생 략>\n나. ${'조건을 모두 만족함. '.repeat(40)}`,
    cut: '수술료는 다음과 같이 산정함.'};
  const rows = Object.entries(bodies).map(([key, body]) => ({...criterion, key, sequence: `${key}:1`, title: `Alpha ${key}`, body}));
  const {document} = await datedCriteriaPage('Alpha', '20261201', rows, rows.map(() => ['20260101']));
  const note = /이 본문에는 빠진 부분이 있습니다/;
  for (const card of document.getElementById('sec-criteria').children.filter(node => node.tagName === 'ARTICLE')) {
    const key = card.dataset.targetId, body = card.children[1];
    const details = body.children.find(node => node.tagName === 'DETAILS' && node.className === 'rev');
    if (key === 'skipped') { details.open = true; details.fire('toggle'); }
    assert.equal(note.test(card.textContent), key !== 'whole', key);
  }
});
