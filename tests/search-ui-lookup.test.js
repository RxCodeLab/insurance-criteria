const test = require('node:test');
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const { page, settled, lookupFixture, criterion } = require('./search-ui-helpers.js');
const fixture = require('./fixtures/lookup_tiers.json');
const responseSpec = require('../drug_criteria/contracts/ranking_spec.json');

const respond = url => url === 'search-index.json' ? fixture.rows : [];
const [diabetes, aliases] = fixture.queries;

async function ready(run, states = ['ready', 'failed']) {
  for (let attempt = 0; attempt < 400; attempt++) {
    if (run('data.criteria.state') === 'ready' && states.includes(run('data.lookup.state'))) return;
    await settled();
  }
  throw new Error('lookup did not settle');
}

const listed = run => JSON.parse(run('JSON.stringify(view.criteria.map(group=>[group.tier,group[0].key]))'));
const section = nodes => nodes.get('#results').children.find(node => node.id === 'sec-criteria');
const counts = nodes => nodes.get('#result-counts').textContent;
const lookupCalls = calls => calls.filter(call => call.url.startsWith('search-lookup.json'));

const datedDefault = require('./fixtures/response/dated_default.json');
const gateCases = require('./fixtures/response/gate_parity_cases.json');

function datedPage(query, day, {damage = null, responseDefault = true, realDates = false, slice = null, documents = [], options = {}} = {}) {
  const f = slice ?? datedDefault;
  const encode = value => new TextEncoder().encode(JSON.stringify(value));
  const digest = bytes => createHash('sha256').update(bytes).digest('hex');
  const index = encode(f.records);
  const originRows = f.origins ?? f.records.map((row, position) => ({source: row.series,
    artifact_sha256: f.origin_digits[position].repeat(64), attachment_ordinal: 1}));
  const origins = encode(originRows);
  const scope = encode({schema_version: 1, build_id: 'published-p3c', as_of: f.day, sources: [],
    benefit_members: f.benefit_members ?? f.coverage.benefit_members, date_members: f.coverage?.date_members ?? [],
    response_feeds: f.response_feeds ?? f.coverage.response_feeds, response_spec: responseSpec,
    response_index_sha256: digest(index), response_origins_sha256: digest(origins),
    response_feed_runs: damage === 'origins' ? [] : originRows.map(row => [responseSpec.filters.criterion_feeds.indexOf(row?.source), 1])});
  let selected = day;
  const servedScope = damage === 'coverage' ? encode({schema_version: 1}) : scope;
  const coverage = {controller: {current: () => selected, select: value => { selected = value }, refreshLinks() {}, paintState() {}},
    pin: {content: 'coverage/phase1.json', dataset: {sha256: digest(scope)}},
    fetch: async () => ({ok: true, arrayBuffer: async () => servedScope.slice().buffer})};
  if (realDates) {
    delete coverage.controller;
    coverage.useDateController = true;
  }
  const empty = {codes: {}, relations: {}, aliases: {}, title_terms: {}, terms: {}, forms: {}, formless: [], generic: []};
  const lookup = lookupFixture({...fixture.lookup, ...empty, ...(f.lookup ?? {}), index_sha256: digest(index)});
  return page('?q=' + encodeURIComponent(query) + '&date=' + day, url => url === 'documents-index.json' ? documents :
    documents.length && url.startsWith('mfds/grams/') ? {build: 'current', grams: {}} : [], coverage,
    {lookup, criteriaIndex: index, responseOrigins: origins, responseDefault, ...options});
}

async function datedSettled(run) {
  for (let attempt = 0; attempt < 400; attempt++) {
    if (!['loading', undefined, null].includes(run('activeDatedResponse?.state')) || run('responsePin===null')) return;
    await settled();
  }
  throw new Error('dated lane did not settle');
}

for (const item of datedDefault.cases) {
  test(`the dated default keeps every published tier for ${item.query} on ${item.date}`, async () => {
    const {run, calls} = datedPage(item.query, item.date);
    await datedSettled(run);
    assert.ok(!calls.some(call => call.url.startsWith('coverage/search-response-origins.json')));
    const first = JSON.parse(run('JSON.stringify(view.criteria[0]?[view.criteria[0].tier,view.criteria[0][0].key,careState(view.criteria[0][0])]:null)'));
    assert.deepEqual(first, item.first);
    assert.equal(run('activeDatedResponse.state'), item.state);
    if (item.reason) assert.deepEqual(JSON.parse(run('JSON.stringify(activeDatedResponse.empty.reason)')), item.reason);
  });
}

const BADGES = `JSON.stringify(data.criteria.rows.map(record=>{
  const find=node=>node.className==='coverage-state'?node:node.children?.filter(child=>typeof child==='object').map(find).find(Boolean);
  const badge=find(revisionNode(record,record,false));
  return [badge?.dataset.status??null,badge?.textContent??null,careState(record)];
}))`;

for (const day of [...new Set(datedDefault.cases.map(item => item.date))]) {
  test(`every rendered row badge on ${day} shows the dated state the ranking uses`, async () => {
    const {run} = datedPage('아픽사반', day, {realDates: true});
    await datedSettled(run);
    assert.equal(run('datedStatus()'), 'ready');
    const badges = JSON.parse(run(BADGES));
    assert.equal(badges.length, datedDefault.records.length);
    for (const [status, text, state] of badges) {
      assert.equal(status, state);
      assert.ok(text);
    }
    run(`coverageDates.select('20201231')`);
    for (const [status, , state] of JSON.parse(run(BADGES))) assert.equal(status, state);
  });
}

for (const item of gateCases.cases) {
  test(`the rendered badges of gate case ${item.id} show the CLI states`, async () => {
    const {run} = datedPage(item.query, item.date, {realDates: true, slice: gateCases});
    await datedSettled(run);
    assert.equal(run('datedStatus()'), 'ready');
    const badges = JSON.parse(run(BADGES));
    const rendered = new Map();
    gateCases.records.forEach((record, index) => {
      const key = record.key + '\u0000' + record.sequence;
      rendered.set(key, [...(rendered.get(key) ?? []), badges[index][0]]);
      assert.equal(badges[index][0], badges[index][2]);
    });
    for (const [target, sequence, state] of item.members) {
      const left = rendered.get(target + '\u0000' + sequence) ?? [];
      assert.ok(left.includes(state), `${item.id} ${target} ${state}`);
      left.splice(left.indexOf(state), 1);
    }
  });
}

test('the dated lane paints its first criteria rows before it requests the lookup', async () => {
  const {run, calls} = datedPage('아픽사반', datedDefault.day, {realDates: true, options: {stage4b: {pinned: () => ({})}}});
  run(`globalThis.lookupAt=[];const original=loadLookup;loadLookup=(...args)=>{lookupAt.push(view?.criteria?.length??0);return original(...args)};
    const digest=crypto.subtle.digest.bind(crypto.subtle);
    globalThis.crypto={subtle:{digest:(...args)=>new Promise(resolve=>setTimeout(()=>resolve(digest(...args)),5))}};`);
  for (let attempt = 0; attempt < 400 && run('lookupAt.length') === 0; attempt++) await new Promise(resolve => setTimeout(resolve, 2));
  const at = JSON.parse(run('JSON.stringify(lookupAt)'));
  assert.ok(at.length > 0);
  assert.ok(at.every(count => count > 0));
  assert.ok(lookupCalls(calls).length > 0);
});

test('rows and supporting lanes do not wait for the dated lane, which adds its states when ready', async () => {
  const {run} = datedPage('아픽사반', datedDefault.day, {realDates: true, options: {stage4b: {pinned: () => ({})}, digestDelay: 1500}});
  run(`globalThis.seen=[];const original=loadLookup;loadLookup=(...args)=>{seen.push([datedStatus(),view?.criteria?.length??0,
      document.querySelectorAll('[data-coverage-state]').length]);return original(...args)};`);
  for (let attempt = 0; attempt < 400 && run('seen.length') === 0; attempt++) await new Promise(resolve => setTimeout(resolve, 2));
  const [[status, rows]] = JSON.parse(run('JSON.stringify(seen)'));
  assert.equal(status, 'loading');
  assert.ok(rows > 0);
  assert.equal(run('activeDatedResponse'), null);
  for (let attempt = 0; attempt < 400 && run('datedStatus()') === 'loading'; attempt++) await new Promise(resolve => setTimeout(resolve, 10));
  await datedSettled(run);
  assert.equal(run('datedStatus()'), 'ready');
  assert.equal(run('activeDatedResponse.state'), 'answered');
});

test('a digest that leaves the painted dated status unchanged does not render the criteria again', async () => {
  const {run} = datedPage('아픽사반', datedDefault.day, {realDates: true, options: {stage4b: {pinned: () => ({})}}});
  await ready(run);
  for (let attempt = 0; attempt < 400 && run('datedPainted') !== 'ready'; attempt++) await settled();
  await datedSettled(run);
  for (let attempt = 0; attempt < 20; attempt++) await settled();
  assert.equal(run('datedPainted'), 'ready');
  run(`globalThis.updates=0;const original=updateCriteria;updateCriteria=(...args)=>{updates++;return original(...args)};
    hashCriteria(data.criteria.responseBytes);`);
  for (let attempt = 0; attempt < 400 && run('datedIndex.hex') === null; attempt++) await settled();
  for (let attempt = 0; attempt < 5; attempt++) await settled();
  assert.equal(run('datedStatus()'), 'ready');
  assert.equal(run('updates'), 0);
});

test('the dated default shows partial and uncovered states and never falls back to the legacy ranking', async () => {
  const partial = datedPage('존재하지않는검색어', datedDefault.day);
  await datedSettled(partial.run);
  const feedIds = /mohw_|hira_|mfds/;
  const partialStatus = partial.nodes.get('#status');
  assert.match(partialStatus.textContent, /시점을 확정하지 못한 개정 3건은 확인하지 못함 \(보건복지부 보험급여 고시\)/);
  assert.doesNotMatch(partialStatus.textContent, feedIds);
  const noteKeys = run => JSON.parse(run('JSON.stringify(stateNotes(true,[]).map(([key])=>key.split(":")[0]))'));
  assert.deepEqual(noteKeys(partial.run).slice(-2), ['empty', 'dated-search-partial']);
  const uncovered = datedPage('존재하지않는검색어', '20201231');
  await datedSettled(uncovered.run);
  const uncoveredStatus = uncovered.nodes.get('#status');
  assert.match(uncoveredStatus.textContent, /확인한 자료에서 일치하는 급여기준 없음 · 이날 확인하지 못한 자료: /);
  assert.doesNotMatch(uncoveredStatus.textContent, feedIds);
  assert.deepEqual(noteKeys(uncovered.run).slice(-2), ['empty', 'dated-search-uncovered']);
  for (const damage of ['coverage', 'origins']) {
    const {run, nodes} = datedPage('아픽사반', datedDefault.day, {damage});
    await datedSettled(run);
    assert.equal(run('activeDatedResponse.state'), 'failed');
    assert.equal(run('view.criteria.length'), 0);
    assert.match(nodes.get('#status').textContent, /진료일 검색 자료를 확인할 수 없어/);
  }
  const legacy = datedPage('아픽사반', datedDefault.day, {responseDefault: false});
  await ready(legacy.run);
  for (let attempt = 0; attempt < 400 && legacy.run('data.coverage.state') !== 'ready'; attempt++) await settled();
  assert.equal(legacy.run('activeDatedResponse'), null);
  assert.equal(legacy.run('view.criteria[0][0].key'), 'apixaban');
});

test('a failed dated check withholds the criteria in the notices panel as it does in the status line', async () => {
  const withheld = '진료일 검색 자료를 확인할 수 없어 급여기준 결과를 표시하지 않습니다.';
  const notice = {...criterion, title: '아픽사반 첨부', body: '아픽사반', role: 'annex', ordinal: 1};
  const {run, nodes, document} = datedPage('아픽사반', datedDefault.day, {damage: 'origins', documents: [notice]});
  await datedSettled(run);
  for (let attempt = 0; attempt < 400 && !document.getElementById('sec-docs'); attempt++) await settled();
  await settled();
  assert.equal(run('activeDatedResponse.state'), 'failed');
  assert.match(nodes.get('#status').textContent, new RegExp(withheld));
  const docs = document.getElementById('sec-docs');
  assert.deepEqual(docs.children.filter(child => child.className === 'meta document-scope').map(child => child.textContent), [withheld]);
  assert.doesNotMatch(docs.textContent, /일치하는 급여기준/);
});

test('a committed query fetches the versioned lookup and lists 유사 기준 rows after the direct tiers', async () => {
  const lookup = lookupFixture(fixture.lookup);
  const { run, calls, nodes } = page('?q=' + encodeURIComponent(diabetes[0]), respond, {}, { lookup });
  await ready(run, ['ready']);
  assert.deepEqual(lookupCalls(calls).map(call => call.url), [`search-lookup.json?v=${lookup.pin.dataset.sha256}`]);
  assert.deepEqual(listed(run), diabetes[1]);
  const block = section(nodes);
  assert.equal(block.children[0].textContent, '급여기준 6개 · 유사 기준 2개');
  const articles = block.children.filter(node => node.className === 'criterion');
  const links = articles.map(article => article.children[0].children.find(child => child.tagName === 'A'));
  assert.deepEqual(articles.map(article => article.children[0].textContent.endsWith('유사 기준')),
    diabetes[1].map(([tier]) => tier === 'semantic'));
  assert.ok(links.at(-1).textContent.endsWith(' 유사 기준'));
  const notes = block.children.filter(node => node.className === 'similar-note');
  assert.equal(notes.length, 1);
  assert.equal(notes[0].firstElementChild.textContent, '유사 기준 2개');
  assert.equal(notes[0].children[1].textContent, '입력한 문구가 그대로 들어 있지 않지만 관련 있을 수 있는 기준입니다.');
  assert.equal(block.children.indexOf(notes[0]) + 1, block.children.indexOf(articles[6]));
  assert.match(counts(nodes), /급여기준 6개/);
  assert.match(counts(nodes), /유사 기준 2개/);
});

test('only 유사 기준 rows keep the direct count at zero and are not an empty result', async () => {
  const lookup = lookupFixture(fixture.lookup);
  const { run, nodes } = page('?q=' + encodeURIComponent(aliases[0]), respond, {}, { lookup });
  await ready(run, ['ready']);
  assert.deepEqual(listed(run), aliases[1]);
  assert.equal(section(nodes).children[0].textContent, '일치하는 급여기준 없음');
  assert.equal(counts(nodes), '유사 기준 6개');
  assert.ok(!nodes.get('#status').children.some(node => node.className === 'empty'));
});

test('the explanation line is absent when no 유사 기준 row is shown', async () => {
  const lookup = lookupFixture({ ...fixture.lookup, terms: {} });
  const { run, nodes } = page('?q=' + encodeURIComponent(diabetes[0]), respond, {}, { lookup });
  await ready(run, ['ready']);
  assert.ok(!section(nodes).children.some(node => node.className === 'similar-note'));
  assert.equal(section(nodes).children[0].textContent, '급여기준 6개');
});

test('no lookup is requested before a query is committed', async () => {
  const lookup = lookupFixture(fixture.lookup);
  const { run, calls } = page('', respond, {}, { lookup });
  for (let attempt = 0; attempt < 5; attempt++) await settled();
  assert.equal(run('data.lookup.state'), 'idle');
  assert.equal(lookupCalls(calls).length, 0);
});

test('a stale cached lookup is fetched again with cache reload', async () => {
  const lookup = lookupFixture(fixture.lookup);
  lookup.stale = 1;
  const { run, calls } = page('?q=' + encodeURIComponent(diabetes[0]), respond, {}, { lookup });
  await ready(run, ['ready']);
  assert.deepEqual(lookupCalls(calls).map(call => call.options.cache), [undefined, 'reload']);
  assert.deepEqual(listed(run), diabetes[1]);
});

test('after a failed lookup new queries do not refetch, and retry reloads', async () => {
  const lookup = lookupFixture(fixture.lookup);
  lookup.failures = 1;
  const { run, calls } = page('?q=' + encodeURIComponent(diabetes[0]), respond, {}, { lookup });
  await ready(run, ['failed']);
  assert.equal(lookupCalls(calls).length, 1);
  assert.deepEqual(listed(run), [['exact_title_alias', 'alias-hit'], ['exact_title_alias', 'title-hit'],
    ['whole_phrase', 'phrase-title'], ['whole_phrase', 'phrase-body'], ['whole_phrase', 'code-hit']]);
  run(`q.value=${JSON.stringify(aliases[0])};commitInput();render()`);
  for (let attempt = 0; attempt < 5; attempt++) await settled();
  assert.equal(lookupCalls(calls).length, 1);
  run("sourceFailures().find(failure=>failure.id==='lookup').retry()");
  await ready(run, ['ready']);
  assert.deepEqual(lookupCalls(calls).map(call => call.options.cache), [undefined, 'reload']);
  assert.deepEqual(listed(run), aliases[1]);
});

test('a stalled lookup times out and the direct results and counts become final', { timeout: 10000 }, async () => {
  const lookup = lookupFixture(fixture.lookup);
  lookup.hold = true;
  const { run, nodes } = page('', respond, {}, { lookup });
  try {
    run('lookupTimeout=30');
    run("q.value='쀍';commitInput();render()");
    for (let attempt = 0; attempt < 5; attempt++) await settled();
    assert.equal(run('data.lookup.state'), 'loading');
    assert.doesNotMatch(nodes.get('#status').textContent, /일치 결과 0건/);
    await new Promise(resolve => setTimeout(resolve, 60));
    await ready(run, ['failed']);
    assert.ok(run('lookupSettled()'));
    assert.match(nodes.get('#status').textContent, /일치 결과 0건/);
  } finally {
    lookup.release();
  }
});

test('a pageless 유사 기준 row with a HIRA source names the label on the HIRA link', async () => {
  const lookup = lookupFixture(fixture.lookup);
  const url = 'https://www.hira.or.kr/rc/insu/insuadtcrtr/InsuAdtCrtrPopup.do?mtgHmeDd=20250101&sno=1&mtgMtrRegSno=1';
  const rows = fixture.rows.map(row => row.key === 'alias-token' ? { ...row, hira_url: url } : row);
  const { run, nodes } = page('?q=' + encodeURIComponent(aliases[0]), sent => sent === 'search-index.json' ? rows : [], {}, { lookup });
  await ready(run, ['ready']);
  const links = node => [...(node.tagName === 'A' ? [node] : []), ...(node.children || []).flatMap(links)];
  const article = section(nodes).children.find(node => node.className === 'criterion'
    && node.children[0].textContent.startsWith('Sitagliptin'));
  const hira = links(article).filter(link => link.href && link.href.startsWith('https://www.hira.or.kr/'));
  assert.equal(hira.length, 1);
  assert.equal(hira[0].getAttribute('aria-label'), `${hira[0].textContent} 유사 기준`);
});

test('a 유사 기준 row without a criterion page names the label on its source link', async () => {
  const lookup = lookupFixture(fixture.lookup);
  const { run, nodes } = page('?q=' + encodeURIComponent(aliases[0]), respond, {}, { lookup });
  await ready(run, ['ready']);
  const links = node => [...(node.tagName === 'A' ? [node] : []), ...(node.children || []).flatMap(links)];
  const articles = section(nodes).children.filter(node => node.className === 'criterion');
  const pageless = articles.filter(article => !links(article.children[0]).length);
  assert.ok(pageless.length >= 1);
  for (const article of pageless) {
    assert.ok(article.children[0].textContent.endsWith('유사 기준'));
    const named = links(article).filter(link => link.getAttribute('aria-label'));
    assert.ok(named.length >= 1);
    for (const link of named) assert.equal(link.getAttribute('aria-label'), `${link.textContent} 유사 기준`);
  }
  const paged = articles.filter(article => links(article.children[0]).length);
  assert.ok(paged.length >= 1);
  assert.ok(paged.every(article => links(article).every(link => !link.getAttribute('aria-label'))));
});

test('a lookup that arrives after the query changed ranks only the current query and hosted replies for old queries are ignored', async () => {
  const lookup = lookupFixture(fixture.lookup);
  lookup.hold = true;
  const { run } = page('?q=' + encodeURIComponent(diabetes[0]), respond, {}, { lookup });
  for (let attempt = 0; attempt < 5; attempt++) await settled();
  assert.equal(run('data.lookup.state'), 'loading');
  run(`q.value=${JSON.stringify(aliases[0])};commitInput();render()`);
  lookup.release();
  await ready(run, ['ready']);
  assert.deepEqual(listed(run), aliases[1]);
  assert.equal(run(`receiveHostedCandidates('당뇨병',['related-hit'])`), false);
  assert.deepEqual(listed(run), aliases[1]);
  run('var firstHosted=beginHostedCandidates(),secondHosted=beginHostedCandidates()');
  assert.equal(run(`receiveHostedCandidates(secondHosted,['title-hit','alias-token','code-hit'])`), true);
  assert.deepEqual(listed(run), [...aliases[1], ['semantic', 'title-hit'], ['semantic', 'code-hit']]);
  assert.equal(run(`receiveHostedCandidates(firstHosted,['related-hit'])`), false);
  assert.deepEqual(listed(run), [...aliases[1], ['semantic', 'title-hit'], ['semantic', 'code-hit']]);
  run(`q.value='당뇨병';commitInput();render()`);
  assert.deepEqual(listed(run), diabetes[1]);
  run(`q.value=${JSON.stringify(aliases[0])};commitInput();render()`);
  assert.equal(run(`receiveHostedCandidates(secondHosted,['related-hit'])`), false);
});
