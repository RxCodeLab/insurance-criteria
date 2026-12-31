const test = require('node:test');
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const core = require('../drug_criteria/site/assets/search-core.js');
const responseSpec = require('../drug_criteria/contracts/ranking_spec.json');
const {page, lookupFixture} = require('./search-ui-helpers.js');
const fixture = require('./fixtures/lookup_tiers.json');

const encode = value => new TextEncoder().encode(JSON.stringify(value));
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
const row = (key, title, body) => ({key, title, body, class_no: '219', class_header: '[219] 기타', action: '변경',
  effective_date: '20250101', notice_number: '2025-1', sequence: '100', source_name: '별지.hwpx', coverage_ordinal: 1});
const defaultRows = [{...row('a', 'Alpha 경구제', '코일 본문'), cited_codes: ['a1234']}, row('b', 'Beta 경구제', '다른 본문'), row('c', 'Gamma 경구제', '세 번째')];

// Holds each request until release(prefix), so a test can order the arrivals.
function slicePage(query, {build = 'b1', served = build, mobile = false, stall = null, once = null, broken = null, products = false, slow = null, outdated = null, ended = null, lookup = {}, find = {}, finderWait = 0, rows = defaultRows, scope: feedName = 'mohw_drug'} = {}) {
  const index = encode(rows), feed = responseSpec.filters.criterion_feeds.indexOf(feedName);
  const members = rows.map(({key}) => ({item_id: key, revision_id: '100', attachment_ordinal: 1, kind: 'operative',
    valid_from: '20250101', valid_to: key === ended ? '20260101' : null, unverified_from: null, proof: [{checked_through: '20261201'}]}));
  const shared = {schema_version: 1, build_id: 'site', as_of: '20261201', sources: [], response_spec: responseSpec,
    response_feeds: {[feedName]: {feed: feedName, scope: feedName, first_covered: '20200101', verified_through: '20261231',
      holes: [], historical: 'verified', last_success: '20261231'}}, response_index_sha256: digest(index), response_origins_sha256: 'f'.repeat(64)};
  const scope = encode({...shared, benefit_members: members, date_members: [], response_feed_runs: [[feed, rows.length]]});
  const files = {'scope.json': {coverage: shared}, 'keys.json': {keys: rows.map(({key}) => key)},
    'heads.json': {day: '20261201', classes: rows.map(item => item.class_header), heads: rows.map((item, at) =>
      [item.title, item.aliases ?? '', at, 20250101, item.key === ended ? 0 : null, at])},
    'past.json': {classes: rows.map(item => item.class_header), heads: rows.map((item, at) =>
      [[19000101, 20250101, 0, item.title, item.aliases ?? '', at], [20250101, 20250101, item.key === ended ? 20260101 : null],
        ...item.key === ended ? [[20260101, 20250101, 0]] : []])},
    'pages.json': {pages: rows.map(item => item.page_path ? item.page_path.slice(9, -5) : [item.key])},
    ...Object.fromEntries(Array.from({length: Math.ceil(rows.length / 8)}, (_, at) => [`blocks/${at}.json`,
      {criteria: rows.map((item, n) => [[[n, feed, item]], [members[n]]]).slice(8 * at, 8 * at + 8)}]))};
  rows.forEach((item, position) => {
    const {searchFields} = core.searchableCriterion(item);
    for (const text of [...searchFields, searchFields[1].replaceAll(' ', '')]) for (const pair of core.slicePairs(text)) {
      const bucket = files[`pairs/${core.sliceBucket(pair)}.json`] ??= {pairs: {}, codes: {}};
      (bucket.pairs[pair] ??= new Set()).add(position);
    }
  });
  // find maps a typed word to the criteria that the build put first for it.
  for (const [word, keys] of Object.entries(find)) for (let n = 0; n < core.SLICE_BUCKETS; n++)
    (files[`find/${n}.json`] ??= {pieces: {}, answers: {}}).answers[word] = keys.map(key => rows.findIndex(item => item.key === key));
  const slice = path => {
    if (path === broken) throw new Error('404');
    const file = files[path] ?? (path.startsWith('find/') ? {pieces: {}, answers: {}} : {pairs: {}, codes: {}});
    const pairs = Object.fromEntries(Object.entries(file.pairs ?? {}).map(([pair, positions]) =>
      [pair, [...positions].map((position, n, all) => position - (all[n - 1] ?? -1))]));
    return {...file, ...(file.pairs ? {pairs} : {}), build: served};
  };
  const waiting = [];
  const held = (url, response) => new Promise((resolve, reject) => waiting.push([url, () => resolve(response), () => reject(new Error('network changed'))]));
  let selected = '20261201';
  const empty = {codes: {}, relations: {}, aliases: {}, title_terms: {}, terms: {}, forms: {}, formless: [], generic: []};
  const view = page('?q=' + encodeURIComponent(query), () => [], {
    controller: {current: () => selected, select: value => { selected = value }, inForceOnly: () => false, refreshLinks() {}, paintState() {}},
    pin: {content: 'coverage/phase1.json', dataset: {sha256: digest(scope)}},
    fetch: () => held('coverage/phase1.json', {ok: true, arrayBuffer: async () => scope.slice().buffer}),
  }, {lookup: lookupFixture({...fixture.lookup, ...empty, ...lookup, index_sha256: digest(index)}), criteriaIndex: index, responseDefault: true,
    products: products ? {pin: {content: 'hira-products.json', dataset: {sha256: products === true ? 'a'.repeat(64) : digest(encode(products))}}, shards: true,
      fetch: url => {
        const file = url.startsWith('search-products/') ? products.files[url.slice(16).split('.')[0]] : products;
        if (products === true || !file) return new Promise(() => {});
        const response = {ok: true, arrayBuffer: async () => encode(file).buffer};
        return slow?.test(url) ? held(url.split('?')[0], response) : Promise.resolve(response);
      }} : null,
    stage4b: {}, mobile, slices: {finderWait, pin: {content: 'search-slices/', dataset: {build, revisions: '4670'}},
      fetch: url => once?.length && url.includes(once[0]) ? once.splice(0)[1]() : stall && url.includes(stall) ? new Promise(() => {}) : (response => slow?.test(url) ? held(url.split('?')[0], response) : Promise.resolve(response))(
        {ok: true, json: async () => ({...slice(url.replace('search-slices/', '').split('?')[0]), ...(outdated && url.includes(outdated) ? {build: 'old'} : {})})}),
      hold: held}});
  const pause = () => new Promise(resolve => setTimeout(resolve, 5));
  return {...view, async release(name, way = 1) {
    for (let attempt = 0; attempt < 900; attempt++) {
      const at = waiting.findIndex(([url]) => url === name);
      if (at >= 0) { waiting.splice(at, 1)[0][way](); await pause(); return; }
      await pause();
    }
    throw new Error('no request for ' + name);
  }, waiting: () => waiting.map(([url]) => url), async until(code) {
    for (let attempt = 0; attempt < 400; attempt++) { if (view.run(code)) return; await pause(); }
    throw new Error('never true: ' + code);
  }};
}
const shown = run => JSON.parse(run('JSON.stringify(view.criteria.map(group=>[group[0].key,careState(group[0])]))'));

test('direct matches show from slices, without counts, until the full index replaces them', async () => {
  const {run, until, release, nodes} = slicePage('alpha');
  await until('data.criteria.partial===true');
  assert.deepEqual(shown(run), [['a', '시행 중']]);
  assert.equal(run('countsComplete()'), false);
  assert.equal(nodes.get('#catalog-stats').textContent, '수록 이력 4,670건');
  await release('search-index.json');
  assert.equal(run('data.criteria.partial'), true);
  await release('coverage/phase1.json');
  await until('data.criteria.partial===false');
  assert.equal(run('data.criteria.rows.length'), 3);
  assert.deepEqual(shown(run), [['a', '시행 중']]);
  assert.equal(nodes.get('#catalog-stats').textContent, '수록 이력 3건');
});

test('the spacing of a typed term does not change what the slices and the full index show', async () => {
  const rows = [row('a', 'Alpha 흡입제', '중증 만성폐쇄성폐질환 환자'), row('b', 'Beta 경구제', '수술 후에도 반드시 확인'), row('c', 'Gamma 주사제', '유전성 혈관부종(HAE)')];
  for (const [query, key] of [['만성 폐쇄성 폐질환', 'a'], ['유전성혈관부종', 'c']]) {
    const {run, until, release} = slicePage(query, {rows});
    await until('data.criteria.partial===true');
    assert.deepEqual(shown(run), [[key, '시행 중']]);
    await release('search-index.json');
    await release('coverage/phase1.json');
    await until('data.criteria.partial===false');
    assert.deepEqual(shown(run), [[key, '시행 중']]);
    const {body} = rows.find(item => item.key === key);
    const [mark] = run(`documentMatch(${JSON.stringify({body, title: ''})},[${JSON.stringify(query)}])`).children.filter(child => child.tagName === 'MARK');
    assert.equal(mark.textContent.replaceAll(' ', ''), query.replaceAll(' ', ''));
  }
  const {run, until, release} = slicePage('에도반', {rows});
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.state==="ready"&&!data.criteria.partial');
  assert.deepEqual(shown(run), []);
});

test('a cancer typed apart lists its drugs from the start, not only the texts that mention it', async () => {
  const rows = [row('dye', '조영술 급여기준', '비호지킨림프종 환자'),
    {...row('drug', 'rituximab', '투여 대상'), class_header: 'Ⅰ › 주요 암종별 항암요법 › 31. 비호지킨림프종(NHL)'}];
  for (const query of ['비호지킨 림프종', '비호지킨림프종']) {
    const {run, until, release} = slicePage(query, {rows});
    await until('data.criteria.partial===true');
    const early = shown(run).map(([key]) => key);
    await release('search-index.json');
    await release('coverage/phase1.json');
    await until('data.criteria.partial===false');
    assert.deepEqual(early, shown(run).map(([key]) => key), query);
    assert.deepEqual([...early].sort(), ['drug', 'dye'], query);
  }
});

test('when the finder finds nothing, the related-criteria data adds no similar rows', async () => {
  const lookup = {targets: [['b', '20250101'], ['c', '20250101']], aliases: {'없는말': [1]}, forms: {}, formless: []};
  const {run, until, release} = slicePage('없는말', {lookup, finderWait: 900});
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('!data.criteria.partial&&data.criteria.state==="ready"&&data.lookup.state==="ready"');
  assert.deepEqual(shown(run), []);
});

test('a text that holds the words close together comes before what the finder finds', async () => {
  const rows = [row('near', '인공관절 치료재료 급여기준', '넣는 경우 슬관절 통증이 있어야 함'), row('far', '그 밖의 기준', '인공관절' + ' 다른 말'.repeat(20) + ' 슬관절'),
    row('like', '비슷한 기준', '없음'), row('buried', '다른 약제', '인공관절과 슬관절에는 인정하지 아니함')];
  const lookup = {targets: rows.map(({key}) => [key, '20250101']), aliases: {'슬관절': [2]}, forms: {}, formless: [0, 1, 2]};
  const {run, until, release} = slicePage('슬관절 인공관절', {rows, lookup, find: {'슬관절인공관절': ['near', 'buried']}});
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.partial===false&&data.criteria.state==="ready"&&data.lookup.state==="ready"');
  assert.deepEqual(shown(run).map(([key]) => key), ['near', 'buried']);
  assert.equal(run('view.criteria[0].matchType'), run('SearchCore.TEXT_WORDS'));
});

test('one-syllable words in a query with no match do not stop the full index', async () => {
  const lookup = {targets: [['b', '20250101']], aliases: {}, forms: {}, formless: []};
  const {run, until, release} = slicePage('폐 약 ct', {lookup});
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.state==="ready"');
  assert.equal(run('data.criteria.rows.length'), 3);
});

// The titles on the page before any card, with their links.
const titlesOf = run => JSON.parse(run(`JSON.stringify([...document.getElementById('sec-titles')?.children||[]].slice(1).map(node=>[node.children[0].children[0].textContent,node.children[0].children[0].href]))`));

test('a leading title shows with its link before the texts arrive, and the card takes its place', async () => {
  const rows = [{...defaultRows[0], page_path: 'criteria/alpha-page.html'}, ...defaultRows.slice(1)];
  const {run, until} = slicePage('alpha', {rows, stall: 'blocks/'});
  await until(`document.getElementById('sec-titles')`);
  assert.deepEqual(titlesOf(run), [['Alpha 경구제', 'criteria/alpha-page.html']]);
  assert.equal(run('view.criteria.length'), 0);
  const whole = slicePage('alpha', {rows});
  await whole.until('data.criteria.partial===true');
  assert.deepEqual(titlesOf(whole.run), []);
  assert.deepEqual(shown(whole.run), [['a', '시행 중']]);
});

test('the early titles leave when the day changes', async () => {
  const {run, until} = slicePage('alpha', {stall: 'blocks/'});
  await until(`document.getElementById('sec-titles')`);
  run(`coverageDates.select('20260701');updateCriteria()`);
  assert.deepEqual(titlesOf(run), []);
});

test('what the finder ranks shows by its titles, the ones in force first', async () => {
  const {run, until} = slicePage('듣는약', {stall: 'blocks/', ended: 'c', find: {듣는약: ['c', 'b']}});
  await until(`document.getElementById('sec-titles')`);
  assert.deepEqual(titlesOf(run).map(([title]) => title), ['Beta 경구제', 'Gamma 경구제']);
});

test('the title in force on another day shows before the texts too', async () => {
  const {run, until} = slicePage('alpha', {stall: 'blocks/', ended: 'a'});
  run(`coverageDates.select('20250701')`);
  await until(`document.getElementById('sec-titles')`);
  assert.deepEqual(titlesOf(run), [['Alpha 경구제', 'criteria/a.html']]);
});

test('no title shows while a text can still decide the first row, for an ended title, or before its first day', async () => {
  for (const [query, options, day] of [['코일', {find: {코일: ['b']}}], ['alpha', {ended: 'a'}], ['alpha', {}, '20240701'], ['alpha', {broken: 'past.json'}, '20260701'], ['a1234', {}]]) {
    const {run} = slicePage(query, {stall: 'blocks/', ...options});
    if (day) run(`coverageDates.select('${day}')`);
    await new Promise(resolve => setTimeout(resolve, 60));
    assert.deepEqual(titlesOf(run), [], query);
  }
});

test('a title in force found by its words shows early, an ended one with the full index', async () => {
  const early = slicePage('경구제 alpha');
  await early.until('data.criteria.partial===true');
  assert.deepEqual(shown(early.run), [['a', '시행 중']]);
  const {run, until, release} = slicePage('경구제 alpha', {ended: 'a'});
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.partial===false&&data.criteria.state==="ready"');
  assert.deepEqual(shown(run), [['a', '종료']]);
});

test('a cancer and a treatment line show from the slices of that cancer', async () => {
  const regimen = (key, cancer, line) => ({series: 'hira_onc', ...row(key, `regimen ${key}`, '투여 요법'), class_header: `항암요법 › 주요 암종별 항암요법 › ${cancer} › 투여단계: ${line}`});
  const {run, until, release} = slicePage('대장암 1차', {scope: 'hira_onc', rows: [
    regimen('c1', '8. 직결장암(Colon and Rectal Cancer)', '1차'), regimen('c2', '8. 직결장암(Colon and Rectal Cancer)', '2차'), regimen('b1', '9. 유방암(Breast Cancer)', '1차')]});
  await until('data.criteria.partial===true');
  assert.deepEqual(shown(run).map(([key]) => key), ['c1']);
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.partial===false&&data.criteria.state==="ready"');
  assert.deepEqual(shown(run).map(([key]) => key), ['c1']);
});

test('a query without a direct match waits for the full index', async () => {
  const {run, until, waiting} = slicePage('없는말');
  await until('coreStarted&&data.criteria.state==="loading"');
  while (!waiting().includes('search-index.json')) await new Promise(resolve => setTimeout(resolve, 5));
  assert.equal(Boolean(run('data.criteria.partial')), false);
  assert.equal(run('data.criteria.state'), 'loading');
});

test('an outdated slice file is ignored and the full index answers', async () => {
  const {run, until, release} = slicePage('alpha', {served: 'old'});
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.state==="ready"');
  assert.equal(Boolean(run('data.criteria.partial')), false);
  assert.deepEqual(shown(run), [['a', '시행 중']]);
});

test('a new query drops the slices of the previous one', async () => {
  const {run, until, release} = slicePage('alpha');
  await until('data.criteria.partial===true');
  run('q.value="beta";commitInput();render()');
  assert.equal(run('data.criteria.partial'), false);
  assert.equal(run('data.criteria.state'), 'loading');
  assert.deepEqual(shown(run), []);
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.state==="ready"');
  assert.deepEqual(shown(run), [['b', '시행 중']]);
});

test('the home page loads the full index at once, and a query typed there reads only the finder files', async () => {
  const {run, until, waiting, release, calls} = slicePage('', {mobile: true});
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.deepEqual(waiting().sort(), ['coverage/phase1.json', 'search-index.json']);
  run('q.value="alpha";commitInput();render()');
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.state==="ready"');
  assert.deepEqual(shown(run), [['a', '시행 중']]);
  assert.ok(!calls.some(({url}) => url.startsWith('search-slices/pairs/')));
});

test('rows and codes of dropped slices cannot answer the next query', async () => {
  const {run, until, release} = slicePage('alpha');
  await until('data.criteria.partial===true');
  run('q.value="a1234";commitInput();render()');
  assert.deepEqual(shown(run), []);
  assert.equal(run('data.criteria.byKey.size'), 0);
  assert.equal(run('data.criteria.codes'), undefined);
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.state==="ready"');
  assert.deepEqual(shown(run).map(([key]) => key), ['a']);
});

test('a slice file that never answers does not hold back the full index', async () => {
  const {run, until, release} = slicePage('alpha', {stall: 'scope.json'});
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.state==="ready"');
  assert.deepEqual(shown(run), [['a', '시행 중']]);
});

test('when the meaning of a query changes, the old list stays until the new rows arrive', async () => {
  const {run, until} = slicePage('alpha');
  await until('data.criteria.partial===true');
  run('effectiveSearchTerms=()=>["beta"];updateCriteria()');
  assert.deepEqual(shown(run), [['a', '시행 중']]);
  await until('view.criteria[0]?.[0].key==="b"');
  assert.deepEqual(shown(run), [['b', '시행 중']]);
  run('effectiveSearchTerms=()=>["gamma"];updateCriteria()');
  run('matchesFilters=()=>false;updateCriteria()');
  assert.deepEqual(shown(run), []);
});

test('late slices cannot replace the full index', async () => {
  const {run, until, release} = slicePage('alpha');
  await until('data.criteria.partial===true');
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.partial===false&&data.criteria.state==="ready"');
  await run('view.slices="";showSlices(view)');
  assert.equal(run('data.criteria.rows.length'), 3);
});

test('the full index does not wait for product names, and other sections wait for the full index', async () => {
  const {run, until, release, waiting} = slicePage('alpha', {products: true});
  await until('data.criteria.partial===true');
  while (!waiting().includes('search-index.json')) await new Promise(resolve => setTimeout(resolve, 5));
  assert.equal(run('data.hiraProducts.state'), 'loading');
  assert.equal(run('Boolean(view.supporting)'), false);
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.partial===false&&view.supporting===true');
});

test('a late reply for an earlier meaning is ignored', async t => {
  const {run, until} = slicePage('alpha');
  await until('data.criteria.partial===true');
  const real = core.criterionSlices;
  t.after(() => { core.criterionSlices = real; });
  let late;
  core.criterionSlices = (terms, brand, load) => terms[0] !== 'beta' ? real(terms, brand, load) :
    real(terms, brand, load).then(found => new Promise(resolve => { late = () => resolve(found); }));
  run('effectiveSearchTerms=()=>["beta"];updateCriteria()');
  run('effectiveSearchTerms=()=>["gamma"];updateCriteria()');
  await until('view.criteria[0]?.[0].key==="c"');
  late();
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.deepEqual(shown(run).map(([key]) => key), ['c']);
});

test('dates are used as soon as they arrive when no slices are on screen', async () => {
  const {run, until, release} = slicePage('');
  run('q.value="alpha";commitInput();render()');
  await release('coverage/phase1.json');
  await until('data.coverage.state==="ready"');
  assert.equal(run('data.criteria.state'), 'loading');
  await release('search-index.json');
  await until('data.criteria.state==="ready"');
  assert.deepEqual(shown(run), [['a', '시행 중']]);
});

test('a late slice that a filter removes does not discard dates that already arrived', async t => {
  const {run, until, release} = slicePage('alpha');
  const real = core.criterionSlices;
  t.after(() => { core.criterionSlices = real; });
  await until('data.criteria.partial===true');
  await release('coverage/phase1.json');
  await until('fullCoverage!==null');
  run('matchesFilters=()=>false;view.slices="";showSlices(view)');
  await until('data.criteria.partial===false');
  assert.equal(run('data.criteria.state'), 'loading');
  assert.equal(run('data.coverage.state'), 'ready');
  assert.equal(run('data.coverage.members.size'), 3);
  await release('search-index.json');
  await until('data.criteria.state==="ready"');
});

test('the home page stops saying that dates are loading once they are in', async () => {
  const {run, until, release} = slicePage('');
  run('var calls=0;const plain=setStatus;setStatus=(...args)=>{calls++;return plain(...args)}');
  await release('coverage/phase1.json');
  await until('data.coverage.state==="ready"&&calls>0');
});

test('what the finder ranks best shows before the large files, whatever the wording, and stays', async () => {
  const {run, until, release, waiting} = slicePage('코골이', {find: {'코골이': ['c', 'a']}});
  await until('data.criteria.partial===true');
  assert.deepEqual(shown(run), [['c', '시행 중'], ['a', '시행 중']]);
  assert.equal(run('view.criteria.every(group=>group.tier==="semantic")'), true);
  await until('coreStarted');
  assert.deepEqual(waiting().sort(), ['coverage/phase1.json', 'search-index.json', 'search-lookup.json'].filter(name => waiting().includes(name)));
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.partial===false');
  assert.deepEqual(shown(run), [['c', '시행 중'], ['a', '시행 중']]);
});

test('a criterion that writes the words stays above the finder order', async () => {
  const {run, until, release} = slicePage('alpha', {find: {alpha: ['c', 'b', 'a']}});
  await until('data.criteria.partial===true');
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.partial===false');
  assert.deepEqual(shown(run).map(([key]) => key), ['a', 'c', 'b']);
});

test('an ended criterion comes after the ones in force', async () => {
  const {run, until} = slicePage('코골이', {find: {'코골이': ['c', 'a']}, ended: 'c'});
  await until('data.criteria.partial===true');
  assert.deepEqual(shown(run).map(([key]) => key), ['a', 'c']);
});

test('a finder file that never answers does not leave the page loading', async () => {
  const {run, until, release} = slicePage('alpha', {stall: 'find/', finderWait: 20});
  await until('coreStarted');
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.partial===false');
  await until('view.found===null');
  assert.deepEqual(shown(run), [['a', '시행 중']]);
});

test('a similar criterion is not shown alone before the better ones arrive', async () => {
  // a shares the letter pairs of the query, so its file comes with the direct matches, but the finder ranks it last.
  const rows = [row('a', 'Alpha 경구제', 'r-hLH r- -c ch ho op'), row('b', 'Beta 경구제', '다른 본문'), row('c', 'Gamma 경구제', '세 번째')];
  const {run, until} = slicePage('r-chop', {rows, find: {rchop: ['c', 'b', 'a']}});
  await until('data.criteria.partial===true&&view.criteria.length>0');
  assert.deepEqual(shown(run).map(([key]) => key), ['c', 'b', 'a']);
  // The same files, arriving after the finder has answered.
  run('dropSlices();view.slices=null;updateCriteria();showSlices(view)');
  await new Promise(resolve => setTimeout(resolve, 30));
  assert.deepEqual(shown(run).map(([key]) => key), ['c', 'b', 'a']);
});

test('a filter chosen before the full index arrives reads every criterion again', async () => {
  const {run, until} = slicePage('alpha');
  await until('data.criteria.partial===true');
  const first = run('view.slices');
  run('activeFilters={area:"기타"};updateCriteria()');
  await until(`view.slices!==${JSON.stringify(first)}`);
  run('activeFilters={};updateCriteria()');
  await until(`view.slices===${JSON.stringify(first)}`);
});

for (const [name, first] of [['fails', () => Promise.reject(new Error('dropped'))], ['answers with an error', () => Promise.resolve({ok: false, status: 503})], ['never arrives', () => new Promise(() => {})]])
  test(`a small file is asked for again when the first request ${name}`, async () => {
    const {run, until, calls} = slicePage('코골이', {find: {'코골이': ['c', 'a']}, once: ['find/', first]});
    await until('data.criteria.partial===true');
    assert.deepEqual(shown(run).map(([key]) => key), ['c', 'a']);
    const asked = calls.map(({url}) => url).filter(url => url.includes('find/'));
    assert.equal(asked.length, new Set(asked).size + 1);
  });

test('a dropped download of the full index is asked for once more', async () => {
  const {run, until, release} = slicePage('alpha');
  run('askAgain=5');
  await until('data.criteria.partial===true');
  await release('search-index.json', 2);
  await release('coverage/phase1.json', 2);
  assert.deepEqual(shown(run), [['a', '시행 중']]);
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.partial===false');
  assert.deepEqual(shown(run), [['a', '시행 중']]);
  assert.equal(run('sourceFailures().some(({id})=>id==="criteria")'), false);
});

for (const lost of [['search-index.json'], ['coverage/phase1.json'], ['search-index.json', 'coverage/phase1.json']])
  test(`rows on screen stay when ${lost.join(' and ')} cannot be had, and the button brings the rest`, async () => {
    const {run, until, release} = slicePage('alpha');
    run('askAgain=5');
    await until('data.criteria.partial===true');
    for (const name of ['search-index.json', 'coverage/phase1.json']) {
      if (lost.includes(name)) await release(name, 2);
      await release(name, lost.includes(name) ? 2 : 1);
    }
    await until('data.criteria.restFailed===true');
    assert.deepEqual(shown(run), [['a', '시행 중']]);
    assert.ok(run('Boolean(document.getElementById("sec-criteria"))'));
    assert.equal(run('searchCoreReady()'), true);
    assert.equal(run('sourceFailures().find(({id})=>id==="criteria").message'), '나머지 급여기준을 불러오지 못했습니다');
    run('void sourceFailures().find(({id})=>id==="criteria").retry()');
    assert.deepEqual(shown(run), [['a', '시행 중']]);
    await release('search-index.json');
    await release('coverage/phase1.json');
    await until('data.criteria.partial===false&&data.criteria.state==="ready"');
    assert.deepEqual(shown(run), [['a', '시행 중']]);
    assert.equal(run('sourceFailures().some(({id})=>id==="criteria")'), false);
  });

test('with nothing on screen a lost full index says so, and the button brings it', async () => {
  const {run, until, release} = slicePage('없는말');
  run('askAgain=5');
  for (const name of ['search-index.json', 'search-index.json', 'coverage/phase1.json', 'coverage/phase1.json']) await release(name, 2);
  await until('data.criteria.state==="failed"');
  assert.equal(run('sourceFailures().find(({id})=>id==="criteria").message'), '급여기준을 불러오지 못했습니다');
  run('void sourceFailures().find(({id})=>id==="criteria").retry()');
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.state==="ready"&&data.coverage.state==="ready"');
});

test('with the full index in place, similar rows wait for the finder', async () => {
  const {run, until, release} = slicePage('코골이', {find: {'코골이': ['c', 'a']}});
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.partial===false');
  run('const kept=view.found;view.found=undefined;updateCriteria()');
  assert.deepEqual(shown(run), []);
  assert.equal(run('countsComplete()'), false);
  run('view.found=kept;updateCriteria()');
  assert.deepEqual(shown(run).map(([key]) => key), ['c', 'a']);
});

test('the files asked for at the top of the page are the ones the search reads', async () => {
  const {readFileSync} = require('node:fs'), {join} = require('node:path'), vm = require('node:vm');
  const core = require('../drug_criteria/site/assets/search-core.js');
  const early = readFileSync(join(__dirname, '../drug_criteria/site/assets/early.js'), 'utf8');
  for (const query of ['코골이 검사', '폐 CT', 'R-CHOP 80세', '유방암', 'HbA1c 연 몇회', '당뇨약', '눈 약']) {
    const asked = [], read = [];
    const metas = {'meta[name="search-slices"]': {content: 's/', dataset: {build: 'b'}}, 'meta[name="search-products"]': {content: 'p.json', dataset: {sha256: 'x'}}};
    const page = {document: {querySelector: name => metas[name]}, location: {search: '?q=' + encodeURIComponent(query)}, URLSearchParams,
      fetch: url => {asked.push(url);return Promise.resolve()}};
    page.globalThis = page;
    vm.runInNewContext(early, page);
    const load = path => {read.push(`s/${path}?v=b`);return Promise.resolve({answers: {}, pieces: {}, pairs: {}, codes: {}, criteria: []})};
    await core.foundSlices(core.finderPhrase(query), load);
    // Without its question words the joined query is another word, so one file may differ.
    assert.ok(read.filter(url => !asked.includes(url)).length <= 1, query);
    read.length = 0;
    await core.criterionSlices([core.searchTerms(query)[0]], '', load);
    const missed = read.filter(url => url.includes('pairs/') && !asked.includes(url));
    assert.ok(missed.length <= 1, `${query} ${missed}`);  // the file of the code
  }
});

test('the texts of what the finder ranks are asked for before the large file of titles arrives', async () => {
  const core = require('../drug_criteria/site/assets/search-core.js'), asked = [];
  const load = path => {
    asked.push(path);
    if (path === 'heads.json') return new Promise(() => {});
    return Promise.resolve({answers: {'코골이': [17]}, pieces: {}});
  };
  core.foundSlices('코골이', load);
  await new Promise(resolve => setTimeout(resolve, 5));
  assert.ok(asked.includes('blocks/2.json'), asked.join(' '));
});

test('when no listed criterion holds the words the finder order stands and nothing else is added', () => {
  const core = require('../drug_criteria/site/assets/search-core.js');
  const words = {scoring: JSON.parse(require('node:fs').readFileSync(require('node:path').join(__dirname, '../drug_criteria/contracts/lookup_scoring.json'), 'utf8')), generic: [], formless: [], forms: {}};
  const listed = {key: 'a', title: '어깨 수술', body: '어깨 관절', sequence: '1', effective_date: '20250101'};
  const near = core.nearCandidates(words, new Map([['a', 3]]), null, ['어깨 힘줄 파열'], {codes: [], relations: [], semantic: [], near: ''}, [listed], () => '시행 중');
  // telling would raise rows that hold one of the words above the finder's order.
  assert.deepEqual([near.titles, near.texts, near.telling, near.near, near.semantic], [[], undefined, undefined, '', []]);
});

test('early titles show without waiting for their addresses', async () => {
  const {run, until} = slicePage('alpha', {stall: 'pages.json', broken: 'blocks/0.json'});
  await until(`document.getElementById('sec-titles')`);
  assert.equal(titlesOf(run)[0][0], 'Alpha 경구제');
  assert.ok(!titlesOf(run)[0][1]);
});

test('the files of an official term are asked for at the top of the page with those of the everyday word', async () => {
  const {readFileSync} = require('node:fs'), {join} = require('node:path'), vm = require('node:vm');
  const core = require('../drug_criteria/site/assets/search-core.js');
  const early = readFileSync(join(__dirname, '../drug_criteria/site/assets/early.js'), 'utf8');
  const names = Object.fromEntries(JSON.parse(readFileSync(join(__dirname, '../drug_criteria/contracts/everyday_names.json'), 'utf8')).map(({word, official}) => [word, official]));
  const files = async (query, table) => {
    const asked = [], read = [], metas = {'meta[name="search-slices"]': {content: 's/', dataset: {build: 'b'}}, 'meta[name="everyday-names"]': {content: JSON.stringify(table)}};
    const page = {document: {querySelector: name => metas[name]}, location: {search: '?q=' + encodeURIComponent(query)}, URLSearchParams, fetch: url => {asked.push(url);return Promise.resolve()}};
    page.globalThis = page;
    vm.runInNewContext(early, page);
    const official = core.officialPhrase(names, core.parseQuery(query).literal);
    assert.notEqual(official, query.toLowerCase(), query);
    await core.criterionSlices([official], '', path => {read.push(`s/${path}?v=b`);return Promise.resolve({pairs: {}, codes: {}, criteria: []})});
    return new Set(read.filter(url => url.includes('pairs/') && !asked.includes(url))).size;
  };
  for (const query of ['가슴 통증', '간질약', '간질 치료', 'ESRD', 'PCI 시술']) {
    assert.ok(await files(query, names) <= 1, query);  // the file of the code
    assert.ok(await files(query, {}) > await files(query, names), query);
  }
});

test('the files of product names asked for at the top of the page are the ones the search reads', () => {
  const {readFileSync} = require('node:fs'), {join} = require('node:path'), vm = require('node:vm');
  const early = readFileSync(join(__dirname, '../drug_criteria/site/assets/early.js'), 'utf8');
  for (const [query, names] of [['키트루다', ['키트루다']], ['젤잔즈', ['젤잔즈']], ['Keytruda', ['keytruda']], ['무릎 연골 주사', ['무릎연골주사']],
    ['폐암 키트루다 단독', ['키트루다', '단독']], ['이매티닙', ['이매티닙']], ['약', ['약']]]) {
    const asked = [], metas = {'meta[name="search-slices"]': {content: 's/', dataset: {build: 'b'}}, 'meta[name="search-products"]': {content: 'p.json', dataset: {sha256: 'x'}}};
    const page = {document: {querySelector: name => metas[name]}, location: {search: '?q=' + encodeURIComponent(query)}, URLSearchParams, fetch: url => {asked.push(url);return Promise.resolve()}};
    page.globalThis = page;
    vm.runInNewContext(early, page);
    for (const name of names) for (const key of [name, core.soundKey(name) && '~' + core.soundKey(name)]) if (key)
      assert.ok(asked.includes(`search-products/${core.hiraNameRoute(key)}.json?v=x`), `${query} ${key}`);
  }
});

// What early.js asks for when the page opens on the query.
function askedAtTop(query, more = '') {
  const {readFileSync} = require('node:fs'), {join} = require('node:path'), vm = require('node:vm');
  const asked = [], metas = {'meta[name="search-slices"]': {content: 's/', dataset: {build: 'b'}}, 'meta[name="search-products"]': {content: 'p.json', dataset: {sha256: 'x'}},
    'meta[name="everyday-names"]': {content: JSON.stringify({'가슴 통증': '흉통'})}};
  const page = {document: {querySelector: name => metas[name]}, location: {search: '?q=' + encodeURIComponent(query) + more}, URLSearchParams, fetch: url => {asked.push(url);return Promise.resolve()}};
  page.globalThis = page;
  vm.runInNewContext(readFileSync(join(__dirname, '../drug_criteria/site/assets/early.js'), 'utf8'), page);
  return asked;
}
const ofNames = urls => urls.filter(url => /^s\/pairs\/|^search-products\/names\//.test(url)).sort();
const finderFiles = async query => {
  const read = [];
  await core.finderScores(query, path => {read.push(`s/${path}?v=b`);return Promise.resolve({answers: {}, pieces: {}})});
  return read;
};

test('a date typed beside other words is left out of the names and pairs asked for at the top, and of nothing else', async () => {
  const {valid} = require('../drug_criteria/site/assets/coverage-date.js');
  for (const [query, alone] of [['20250601 키트루다', '키트루다'], ['키트루다 2025-06-01', '키트루다'], ['2025.06.01 Keytruda', 'keytruda'], ['키트루다 2025/06/01 100mg', '키트루다 100mg'],
    ['2025년 6월 1일 무릎 연골  주사', '무릎 연골 주사'], ['폐암 20240229 키트루다', '폐암 키트루다'], ['자71 20250601', '자71'], ['가슴 통증 20250601', '가슴 통증'],
    ['2025–06–01 키트루다', '키트루다'], ['키트루다 2025-06-01?', '키트루다']]) {
    const parsed = core.parseQuery(query, '', valid), asked = askedAtTop(query);
    assert.deepEqual([parsed.inline, parsed.query], [true, core.parseQuery(alone).query], query);
    assert.deepEqual(ofNames(asked), ofNames(askedAtTop(alone)), query);
    for (const url of await finderFiles(query)) assert.ok(asked.includes(url), `${query} ${url}`);
    // The joined word without its date is another word, so one file may differ.
    assert.ok((await finderFiles(core.finderPhrase(parsed.query))).filter(url => !asked.includes(url)).length <= 1, query);
    for (const name of ['scope', 'heads', 'drugs', 'pages', 'past']) assert.ok(asked.includes(`s/${name}.json?v=b`), `${query} ${name}`);
  }
});

test('a date alone, an impossible one, two dates, codes and doses stay in what is asked for at the top', () => {
  const {valid} = require('../drug_criteria/site/assets/coverage-date.js');
  for (const query of ['20250601', '2025-06-01', '20250601?', '키트루다 20250230', '20230229 키트루다', '키트루다 2025-13-01', '키트루다 2025-06/01', '20250601 키트루다 20250701', '640000010 키트루다',
    '고시 2025-117', '키트루다 100mg', '키트루다20250601', '2025년6월1일 키트루다']) {
    const asked = askedAtTop(query), typed = query.replace('?', '');
    assert.equal(core.parseQuery(query, '', valid).inline, false, query);
    assert.deepEqual(['', '&date=20250601'].map(more => askedAtTop(query, more).includes('s/past.json?v=b')), [false, true], query);
    for (const pair of core.slicePairs(typed)) assert.ok(asked.includes(`s/pairs/${core.sliceBucket(pair)}.json?v=b`), `${query} ${pair}`);
    assert.ok(asked.includes(`search-products/${core.hiraNameRoute(typed.replaceAll(' ', ''))}.json?v=x`), query);
  }
});

test('under a filter the finder ranks only the criteria that pass it', async () => {
  const filed = (key, cancer) => ({...row(key, `regimen ${key}`, '투여 대상'), class_header: `Ⅰ › 주요 암종별 항암요법 › ${cancer}`, series: 'hira_onc'});
  const others = Array.from({length: 12}, (_, n) => filed(`lung${n}`, '20. 비소세포폐암')), rows = [...others, filed('stomach', '9. 위암')];
  const {run, until, release} = slicePage('듣는약', {rows, find: {듣는약: rows.map(({key}) => key)}});
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('data.criteria.state==="ready"&&!data.criteria.partial&&view.found');
  assert.equal(shown(run).length, 10);
  run('activeFilters={cancer:"위암"};updateCriteria()');
  assert.deepEqual(shown(run), [['stomach', '시행 중']]);
  run('activeFilters={};updateCriteria()');
  assert.equal(shown(run).length, 10);
});

const brandIndex = {version: 1, aliases: {'알파정': 'alphanib', '베타정': 'betanib'}, names: {'알파정': ['1'], '베타정': ['2']},
  rows: [['1', '알파정10밀리그램', '', '', '급여', '', '', '', '', 'alphanib', '', '219'], ['2', '베타정10밀리그램', '', '', '급여', '', '', '', '', 'betanib', '', '219']],
  links: {}, criteria: {}};
const brandRows = [row('named', 'Alphanib 경구제 (품명: 알파정)', '투여 대상'), row('body', '병용 요법', 'alphanib 병용'), row('related', 'Gamma 경구제', '세 번째'),
  row('found', 'Delta 경구제', '네 번째'), row('looked', 'Epsilon 경구제', '다섯 번째')];
const brandLookup = {targets: brandRows.map(({key}) => [key, '20250101']), relations: {alphanib: [2]}, aliases: {alphanib: [4], betanib: [4]}};
const brandPage = (query, options = {}) => slicePage(query, {rows: brandRows, products: brandIndex, lookup: brandLookup,
  find: Object.fromEntries(['알파정', '베타정', 'alphanib', 'betanib'].map(word => [word, ['found', 'named']])), ...options});
const tiers = run => JSON.parse(run('JSON.stringify(view.criteria.map(group=>[group[0].key,group.tier]))'));
async function whole({release, until}) {
  await release('search-index.json');
  await release('coverage/phase1.json');
  await until('!data.criteria.partial&&data.criteria.state==="ready"&&data.lookup.state==="ready"&&data.hiraProducts.state==="ready"&&view.found!==undefined');
}

test('a confirmed product name shows its direct and related criteria and nothing merely similar', async () => {
  const view = brandPage('알파정');
  await view.until('data.criteria.partial===true&&view.criteria.length>0');
  await view.until('view.found?.length===2');
  view.run('updateCriteria()');
  assert.ok(view.run('Boolean(searchMeaning([view.query]).brand)'));
  const early = tiers(view.run);
  assert.deepEqual([early[0], early.some(([, tier]) => tier === 'semantic')], [['named', 'exact_title_alias'], false]);
  await whole(view);
  assert.deepEqual(tiers(view.run), [['named', 'exact_title_alias'], ['body', 'exact_title_alias'], ['related', 'related']]);
});

test('a confirmed product name without a criterion shows no similar one, early or with the full index', async () => {
  const view = brandPage('베타정');
  view.run('var seen=[];const drawn=updateCriteria;updateCriteria=(...args)=>{const kept=drawn(...args);seen.push(...view.criteria.map(([first])=>first.key));return kept}');
  await whole(view);
  assert.deepEqual(tiers(view.run), []);
  assert.equal(view.run('seen.join()'), '');
});

test('without the finder a confirmed product name gets no similar criteria from the related-criteria data', async () => {
  for (const [query, expected] of [['알파정', ['named', 'body', 'related']], ['베타정', []]]) {
    const view = brandPage(query, {stall: 'find/', finderWait: 20});
    await whole(view);
    assert.equal(view.run('view.found'), null);
    assert.deepEqual(tiers(view.run).map(([key]) => key), expected, query);
  }
});

test('a query that is no product name keeps its similar criteria, with and without the finder', async () => {
  for (const [options, similar] of [[{}, 'found'], [{stall: 'find/', finderWait: 20}, 'looked']]) {
    const view = brandPage('alphanib', options);
    await whole(view);
    assert.equal(view.run('searchMeaning([view.query]).brand'), null);
    assert.deepEqual(tiers(view.run).slice(-2), [['related', 'related'], [similar, 'semantic']]);
  }
});

// The name of the product arrives after the page has stopped waiting for it.
const lateName = (query, options = {}) => {
  // The page waits 1.5 seconds for a name, from the moment it opens. A test need not.
  const real = globalThis.setTimeout;
  globalThis.setTimeout = (call, delay, ...args) => real(call, delay === 1500 ? 10 : delay, ...args);
  let view;
  try { view = brandPage(query, {slow: /hira-products/, ...options}); } finally { globalThis.setTimeout = real; }
  return {...view, name: async () => {
    await view.release('hira-products.json');
    await view.until('Boolean(searchMeaning([view.query]).brand)');
    await new Promise(resolve => setTimeout(resolve, 30));
  }};
};
const keysOf = run => tiers(run).map(([key]) => key);

test('a product name that arrives late takes the similar criteria away while the full index is still out', async () => {
  const view = lateName('베타정');
  await view.until('view.criteria.length>0');
  assert.deepEqual(tiers(view.run), [['found', 'semantic'], ['named', 'semantic']]);
  await view.name();
  assert.deepEqual([tiers(view.run), view.run('data.criteria.partial'), view.run('data.criteria.state')], [[], false, 'loading']);
  await whole(view);
  assert.deepEqual(tiers(view.run), []);
});

test('a product name that arrives late takes the similar criteria away before and after the full index is lost', async t => {
  const real = core.criterionSlices;
  t.after(() => { core.criterionSlices = real; });
  for (const first of [true, false]) for (const lost of [['search-index.json'], ['search-index.json', 'coverage/phase1.json']]) {
    core.criterionSlices = (terms, brand, load, plain) => !first && brand ? real(['delta'], '', load) : real(terms, brand, load, plain);
    const view = lateName('베타정');
    view.run('askAgain=5');
    await view.until('view.criteria.length>0');
    if (first) await view.name();
    for (const file of ['search-index.json', 'coverage/phase1.json']) {
      if (lost.includes(file)) await view.release(file, 2);
      await view.release(file, lost.includes(file) ? 2 : 1);
    }
    await view.until('data.criteria.restFailed===true');
    if (!first) await view.name();
    assert.deepEqual([tiers(view.run), view.run('data.criteria.state')], [[], 'failed'], `${first} ${lost}`);
    assert.deepEqual([view.run('data.coverage.state'), view.run('searchCoreReady()')], [lost.length === 2 ? 'failed' : 'ready', true]);
    assert.equal(view.run('sourceFailures().find(({id})=>id==="criteria").message'), '급여기준을 불러오지 못했습니다');
    view.run('void sourceFailures().find(({id})=>id==="criteria").retry()');
    await whole(view);
    assert.deepEqual(tiers(view.run), []);
  }
});

test('small files without a direct match do not bring the similar criteria back, nor do files that never answer', async t => {
  const real = core.criterionSlices;
  t.after(() => { core.criterionSlices = real; });
  for (const answer of [load => real(['delta'], '', load), () => new Promise(() => {}), async () => { throw new Error('404'); }]) {
    core.criterionSlices = (terms, brand, load, plain) => brand ? answer(load) : real(terms, brand, load, plain);
    const view = lateName('베타정');
    await view.until('view.criteria.length>0&&Boolean(view.whole)');
    await view.name();
    assert.deepEqual([tiers(view.run), view.run('data.criteria.partial')], [[], false]);
  }
});

test('a product name that arrives late keeps the direct criteria on screen, whatever the small files do next', async t => {
  const real = core.criterionSlices;
  t.after(() => { core.criterionSlices = real; });
  // Its text writes the typed name, and the finder lists it beside the similar ones.
  const rows = [...brandRows, row('written', 'Zeta 경구제', '알파정 투여 후')];
  for (const [answer, last] of [[real, ['named']], [() => new Promise(() => {}), ['named', 'written']]]) {
    core.criterionSlices = (terms, brand, load, plain) => brand ? answer(terms, brand, load, plain) : real(terms, brand, load, plain);
    const view = lateName('알파정', {rows, find: {'알파정': ['found', 'written', 'named']}});
    await view.until('view.criteria.length>0');
    assert.deepEqual(keysOf(view.run), ['named', 'written']);
    view.run('var least=9;const drawn=updateCriteria;updateCriteria=(...args)=>{const kept=drawn(...args);least=Math.min(least,view.criteria.length);return kept}');
    await view.name();
    assert.deepEqual([keysOf(view.run), view.run('least>0')], [last, true]);
  }
});

test('a direct criterion among what the finder ranked stays when the product name arrives late', async t => {
  const real = core.criterionSlices;
  t.after(() => { core.criterionSlices = real; });
  // Before the name nothing holds the typed word; the name says which of the finder's criteria is its own.
  const rows = [row('own', 'Betanib 경구제', '투여 대상'), ...brandRows];
  const options = {rows, find: {'베타정': ['found', 'own']}, lookup: {}};
  for (const answer of [real, (terms, brand, load) => real(['delta'], '', load), () => new Promise(() => {})]) {
    core.criterionSlices = (terms, brand, load, plain) => brand ? answer(terms, brand, load, plain) : real(terms, brand, load, plain);
    const view = lateName('베타정', options);
    await view.until('view.criteria.length>0');
    assert.deepEqual(tiers(view.run), [['found', 'semantic'], ['own', 'semantic']]);
    await view.name();
    assert.deepEqual(tiers(view.run), [['own', 'exact_title_alias']]);
  }
});

test('early titles that are merely similar leave with the late product name and do not come after it', async () => {
  const drawn = lateName('베타정', {stall: 'blocks/'});
  await drawn.until(`document.getElementById('sec-titles')`);
  assert.deepEqual(titlesOf(drawn.run).map(([title]) => title), ['Delta 경구제', 'Alphanib 경구제 (품명: 알파정)']);
  await drawn.name();
  assert.deepEqual(titlesOf(drawn.run), []);
  const waiting = lateName('베타정', {slow: /hira-products|heads/, stall: 'blocks/'});
  await waiting.until('Boolean(view.slices)');
  await waiting.name();
  await waiting.release('search-slices/heads.json');
  await new Promise(resolve => setTimeout(resolve, 30));
  assert.deepEqual(titlesOf(waiting.run), []);
  const direct = lateName('알파정', {stall: 'blocks/'});
  await direct.until(`document.getElementById('sec-titles')`);
  await direct.name();
  assert.deepEqual(titlesOf(direct.run).map(([title]) => title), ['Alphanib 경구제 (품명: 알파정)']);
});

test('the name alone confirms a product, before the file of its products arrives', async () => {
  const route = core.hiraNameRoute('베타정'), group = 'e'.repeat(64);
  const shard = {queries: {'베타정': ['betanib', '베타', group, ['2'], false, '베타', ['219']]}, rows: [], links: {}, criteria: {}};
  const products = {version: 2, routes: {[route]: digest(encode(shard))}, files: {[route]: shard}};
  for (const [options, ready] of [[{}, 'view.criteria.length>0'], [{stall: 'blocks/'}, `document.getElementById('sec-titles')`], [{}, 'coreArrived&&view.criteria.length>0']]) {
    const view = lateName('베타정', {products, ...options});
    if (ready.startsWith('core')) for (const file of ['search-index.json', 'coverage/phase1.json']) await view.release(file);
    await view.until(ready);
    await view.name();
    assert.deepEqual([view.run('data.hiraProducts.state'), tiers(view.run), titlesOf(view.run)], ['loading', [], []], ready);
  }
});

test('a late reply about a product cannot change the next query or the full index', async t => {
  const real = core.criterionSlices;
  t.after(() => { core.criterionSlices = real; });
  let late;
  core.criterionSlices = (terms, brand, load, plain) => brand ? new Promise(resolve => { late = () => real(['delta'], '', load).then(resolve); }) : real(terms, brand, load, plain);
  const next = brandPage('베타정');
  await next.until('Boolean(view.slices)&&Boolean(searchMeaning([view.query]).brand)');
  next.run('q.value="gamma";commitInput();render()');
  await next.until('view.criteria.length>0');
  const before = tiers(next.run);
  assert.deepEqual(before[0], ['related', 'whole_phrase']);
  late();
  await new Promise(resolve => setTimeout(resolve, 30));
  assert.deepEqual(tiers(next.run), before);
  const full = lateName('베타정');
  await full.until('view.criteria.length>0');
  await full.name();
  await whole(full);
  late();
  await new Promise(resolve => setTimeout(resolve, 30));
  assert.deepEqual([full.run('data.criteria.rows.length'), full.run('data.criteria.partial'), tiers(full.run)], [5, false, []]);
});

// Counts how often the row that no brand here names is read: once for each scan of the titles.
const scanned = (heads, at) => {
  const counted = {reads: 0};
  counted.heads = new Proxy(heads, {get: (rows, name) => { if (name === String(at)) counted.reads++; return Reflect.get(rows, name); }});
  return counted;
};

test('the titles and the cards of a product share one scan of the titles', async () => {
  const today = scanned(brandRows.map((item, at) => [item.title, '', at, 20250101, null, at]), 4);
  const file = {build: 'b1', day: '20261201', classes: brandRows.map(item => item.class_header), heads: today.heads};
  const view = brandPage('알파정', {stall: 'blocks/', once: ['heads.json', () => Promise.resolve({ok: true, json: async () => file})]});
  await view.until(`document.getElementById('sec-titles')`);
  await view.until('sliceFiles.has("blocks/0.json")');
  assert.deepEqual(titlesOf(view.run), [['Alphanib 경구제 (품명: 알파정)', 'criteria/named.html']]);
  assert.equal(today.reads, 1);
});

test('the shared titles of a product are those of its day, its name and its build', async () => {
  const build = (title = 'Alphanib 경구제 (품명: 알파정)') => ({
    'heads.json': {day: '20261201', classes: ['[219] 기타', '[421] 기타'], heads: [[title, '', 0, 20250101, null, 0], ['Betanib 경구제 (품명: 베타정)', '', 0, 20250101, null, 1],
      ['Alphanib 주사제', '', 1, 20250101, 20260101, 2], ['Zeta 경구제', '', 0, 20250101, null, 3]]},
    'past.json': {classes: ['[219] 기타', '[421] 기타'], heads: [[[20250101, 20250101, null, title, '', 0]], [[20250101, 20250101, null, 'Betanib 경구제 (품명: 베타정)', '', 0]],
      [[20250101, 20250101, 20260101, 'Alphanib 주사제', '', 1], [20260101, 20250101, 0]], [[20250101, 20250101, null, 'Zeta 경구제', '', 0]]]},
    'scope.json': {coverage: {}}, 'drugs.json': {drugs: {}}, 'blocks/0.json': {criteria: [0, 1, 2, 3].map(at => [[[at, 0, {key: at}]], []])}});
  const files = build(), today = scanned(files['heads.json'].heads, 3), broken = new Set();
  files['heads.json'].heads = today.heads;
  const reader = files => async path => { if (broken.has(path)) throw new Error('404'); return files[path] ?? {pairs: {}, codes: {}}; };
  const load = reader(files), day = '20261201', then = '20250701';
  const plain = (name, classes, day, typed = '') => ({typed, day, brand: [name, new Set(classes)]});
  const titles = async (phrase, plain, from = load) => { const found = await core.firstTitles([phrase], phrase, plain, from); return [found.map(([title]) => title), found.similar]; };
  const cards = async (phrase, plain, from = load) => (await core.criterionSlices([phrase], plain.brand[0], from, plain)).raw.map(({key}) => key);
  const alpha = () => plain('알파', ['219'], day);
  // A file that fails is asked for again.
  broken.add('heads.json');
  await assert.rejects(titles('alphanib', alpha()));
  broken.clear();
  // Both ask at the same moment, each with its own copy of the brand.
  const [shownTitles, shownCards] = await Promise.all([titles('alphanib', alpha()), cards('alphanib', alpha())]);
  assert.deepEqual([shownTitles, shownCards, today.reads], [[['Alphanib 경구제 (품명: 알파정)', 'Alphanib 주사제'], false], [0, 2], 1]);
  assert.deepEqual([await titles('alphanib', alpha()), await cards('alphanib', alpha()), today.reads], [shownTitles, shownCards, 1]);
  // Any other question is answered on its own, and its answer is the one of a page that asks nothing else.
  const others = [['alphanib', ['알파', ['421'], day]], ['alphanib', ['알파', ['219'], day, '알파정']], ['alphanib', ['없음', ['219'], day]], ['betanib', ['알파', ['219'], day]], ['betanib', ['베타', ['219'], day]]];
  for (const [at, [phrase, asked]] of others.entries()) {
    assert.deepEqual(await titles(phrase, plain(...asked)), await titles(phrase, plain(...asked), reader(build())), phrase + asked);
    assert.equal(today.reads, at + 2);
  }
  assert.deepEqual(await titles('gammanib', plain('감마', ['219'], day)), [[], true]);
  // Another day has its own titles, and they are missing only as long as their file is.
  broken.add('past.json');
  assert.deepEqual(await titles('alphanib', plain('알파', ['219'], then)), [[], undefined]);
  broken.clear();
  const past = await core.headsOn(then, load), counted = scanned(past.heads, 3);
  past.heads = counted.heads;
  assert.deepEqual(await Promise.all([titles('alphanib', plain('알파', ['421'], then)), cards('alphanib', plain('알파', ['421'], then))]),
    [[['Alphanib 경구제 (품명: 알파정)', 'Alphanib 주사제'], false], [0, 2]]);
  assert.equal(counted.reads, 1);
  assert.deepEqual(await titles('alphanib', alpha()), shownTitles);
  assert.deepEqual((await titles('alphanib', alpha(), reader(build('Alphanib 새 제목'))))[0], ['Alphanib 새 제목', 'Alphanib 주사제']);
});
