const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { runInNewContext } = require('node:vm');
const { page, settled, lookupFixture, criterion } = require('./search-ui-helpers.js');
const tiers = require('./fixtures/lookup_tiers.json');
const core = require('../drug_criteria/site/assets/search-core.js');

const cardData = {
  version: 1, aliases: { '키트루다': 'pembrolizumab', '펨브롤리주맙': 'pembrolizumab' },
  names: { '키트루다': ['073400340'] },
  rows: [
    ['073400340', '키트루다주', '제조사', '111501ATB', '급여', '638', '20260101', '전문', '정', 'pembrolizumab'],
    ['073400341', '품목 B', '제조사', '111501ATB', '급여', '', '20260101', '전문', '정', 'pembrolizumab'],
  ],
  links: { '073400340': ['a', 'ingredient_title_or_alias'] }, criteria: { a: ['Pembrolizumab', 'criteria/a.html'] },
};

async function ready(run) {
  const deadline = Date.now() + 1000;
  while (Date.now() < deadline) {
    if (run("data.criteria.state==='ready'&&data.hiraProducts.state==='ready'&&lookupSettled()")) return;
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  throw Error('search results did not settle');
}

const commit = (run, query) => run(`q.value=${JSON.stringify(query)};commitInput();render()`);
const productCalls = calls => calls.filter(call => call.url.startsWith('search-products.json'));

test('pinned HIRA shards load only for the query and one expandable ingredient card leads', async () => {
  const name = core.hiraProductRoute('키트루다');
  const other = core.hiraProductRoute('Unused');
  const route = `search-products/${name}.json`;
  const group = lookupFixture({
    rows: [...cardData.rows,
      ['073400342', '현재 품목', '', '111501ATB', '급여', '300', '20260101', '전문', '정', 'pembrolizumab'],
      ['073400339', '삭제 품목', '', '111501ATB', '삭제', '', '20181006', '전문', '정', 'pembrolizumab'],
    ],
    links: cardData.links, criteria: cardData.criteria,
  });
  const groupHash = group.pin.dataset.sha256;
  const groupPath = `search-products/groups/${groupHash}.json`;
  const bucket = lookupFixture({
    queries: {'키트루다': ['pembrolizumab', '키트루다', groupHash, ['073400340', '073400344']]},
    rows: [['073400344', '다른 품목', '', '222222ATB', '급여', '500', '20260101', '전문', '정', 'other']],
    links: {}, criteria: {},
  });
  const products = lookupFixture({version: 2, routes: {[name]: bucket.pin.dataset.sha256.slice(0, 32), [other]: 'unused'}});
  products.pin.content = 'search-products.json';
  products.shards = true;
  bucket.stale = 1;
  const pinnedFetch = products.fetch;
  products.fetch = (url, options) => {
    const path = url.split('?')[0];
    if (path === route) return bucket.fetch(url, options);
    if (path === groupPath) return group.fetch(url, options);
    assert.equal(path, products.pin.content);
    return pinnedFetch(url, options);
  };
  const { run, nodes, calls } = page('', url => url === 'search-index.json'
    ? [{...criterion, title: 'Pembrolizumab'}] : [], {}, { products });
  await settled();
  assert.equal(productCalls(calls).length, 0);
  commit(run, '키트루다');
  await ready(run);
  assert.deepEqual(calls.filter(call => call.url.startsWith('search-products')).map(call =>
    [call.url.split('?')[0], call.options.cache]), [
    ['search-products.json', undefined], [route, undefined], [route, 'reload'], [groupPath, undefined],
  ]);
  const results = nodes.get('#results').children;
  assert.deepEqual(results.slice(0, 2).map(node => node.id), ['sec-criteria', 'sec-hira-products']);
  const card = results[1].children.find(node=>node.tagName==='ARTICLE');
  const [lead] = card.children[1].children;
  assert.match(lead.textContent, /보험코드 073400340.*급여구분 급여.*638원 \/ 정 \(적용일 2026-01-01\).*전문/);
  assert.equal(lead.children[1].children[1].href, 'criteria/a.html');
  assert.deepEqual(results[2].children.slice(1, -1).map(group => group.tagName), ['ARTICLE', 'ARTICLE']);
  const more = results[2].children.at(-1);
  assert.equal(more.textContent, '삭제·비급여 품목 1개 보기');
  assert.equal(more.children.length, 1);
  more.open = true;
  more.fire('toggle');
  assert.match(more.children[1].textContent, /보험코드 073400339.*급여구분 삭제.*적용일 2018-10-06/);
});

test('a cited exact criterion leads an exact insurance-code card', async () => {
  const products = lookupFixture(cardData);
  products.pin.content = 'search-products.json';
  const lookup = lookupFixture({...tiers.lookup, targets: [['a', '20260101']], codes: { '073400340': [0] },
    aliases: {}, relations: {}, terms: {}, title_terms: {}, forms: {}, formless: []});
  const { run, nodes } = page('?q=073400340', url => url === 'search-index.json' ? [criterion] : [], {}, { products, lookup });
  await ready(run);
  assert.deepEqual(nodes.get('#results').children.slice(0, 2).map(node => node.id), ['sec-criteria', 'sec-hira-products']);
  assert.equal(run('view.criteria[0].tier'), 'exact_code');
});

test('HIRA cards omit blank prescription classifications', async () => {
  const code = 'A19700871';
  const data = {...cardData, rows: [[code, '큐리제닉정', '삼환제약', '286500ATB', '비급여', '0', '20020401', '', '정']]};
  const products = lookupFixture(data);
  products.pin.content = 'search-products.json';
  const {run, nodes} = page(`?q=${code}`, () => [], {}, {products});
  await ready(run);
  const section = nodes.get('#results').firstElementChild;
  assert.equal(section.firstElementChild.textContent, '약가기준 품목 1개 (비급여)');
  const row = section.children.find(node=>node.tagName==='ARTICLE').children[1].children[0];
  assert.match(row.textContent, /급여구분 비급여.*상한금액 0원.*업체 삼환제약/);
  assert.doesNotMatch(row.textContent, /전문\/일반|자료 없음/);
});

test('an MFDS result settling last puts the empty criterion panel ahead of the product card', async () => {
  const products = lookupFixture(cardData);
  products.pin.content = 'search-products.json';
  products.hold = true;
  const lookup = lookupFixture({...tiers.lookup, targets: [], codes: {}, aliases: {}, relations: {}, terms: {},
    title_terms: {}, forms: {}, formless: [], generic: []});
  lookup.hold = true;
  let finishGrams;
  const grams = new Promise(resolve => { finishGrams = resolve; });
  const one = {
    build: 'current', item_seq: [1], item_name: ['키트루다주'], content_group: [1], detail_version: ['v1'],
    revision_count: [0], entp_name: [0], main_item_ingr: [0], main_item_ingr_eng: [0], permit_date: [0],
    withdrawn: [0], dicts: {entp_name: ['제조사'], main_item_ingr: ['펨브롤리주맙'],
      main_item_ingr_eng: ['Pembrolizumab'], permit_date: ['20200101'], withdrawn: ['']},
  };
  const { run, nodes } = page('?q=키트루다', url => {
    if (url.startsWith('mfds/grams/')) return grams;
    if (url.startsWith('mfds/search-index')) return one;
    return [];
  }, {}, {products, lookup});
  await settled();
  products.hold = false;
  products.release();
  await settled();
  lookup.hold = false;
  lookup.release();
  await ready(run);
  assert.equal(run("data.lookup.state"), 'ready');
  assert.equal(run("view.products.state"), 'loading');
  assert.equal(nodes.get('#results').firstElementChild.id, 'sec-hira-products');
  const postings = Array.from({length: 81}, (_, i) => i);
  finishGrams({build: 'current', grams: {'키트': postings, '트루': postings, '루다': postings}});
  for (let i = 0; i < 400 && run("view.products.state==='loading'"); i++) await settled();
  assert.equal(run('view.products.state'), 'ready');
  const results = nodes.get('#results').children;
  assert.equal(results[0].id, 'sec-criteria');
  assert.equal(results[1].id, 'sec-hira-products');
  assert.match(results[0].children[0].textContent, /^‘키트루다’ → 성분명 ‘.+’$/);
  assert.equal(results[0].children.length, 2);
  assert.equal(results[0].children[1].tagName, 'P');
  assert.match(results[0].textContent, /일치하는 급여기준 없음/);
});


test('the parity receipt captures rendered numeric and alphanumeric HIRA insurance codes', () => {
  const source = readFileSync(require.resolve('../eval/public_search_browser.js'), 'utf8');
  const capture = runInNewContext(source + '\nrenderedHiraProductCode');
  const { run } = page();
  const card = run('(row, index) => hiraProductRow(row, index)');
  for (const code of ['641900141', 'A01505891', 'E00750181', 'W11960321', '12345678A']) {
    const row = [code, ...cardData.rows[0].slice(1)];
    const facts = card(row, cardData).children.find(node => node.className === 'meta facts');
    assert.equal(capture(facts.textContent), code);
  }
  assert.equal(capture('보험코드 123456789X · 급여구분 자료 없음'), null);
});


test('a criterion shared by a price group is written once and every linked row keeps a short link', () => {
  const rows = ['073400340', '073400341', '073400342'].map(code => [code, `품목 ${code}`, ...cardData.rows[0].slice(2)]);
  const link = ['a', 'ingredient_title_or_alias'];
  const draw = (codes, criteria = cardData.criteria, links = Object.fromEntries(codes.map(code => [code, link]))) => {
    const card = page().run('(rows, index) => hiraIngredientCard(["111501ATB", rows], index)')(rows, {...cardData, links, criteria});
    const list = card.children.find(node => node.tagName?.toLowerCase() === 'ul');
    return {card, heads: card.children.filter(node => node.textContent.startsWith('급여기준 ')).map(node => node.textContent),
      brief: list.children.map(row => row.children.find(node => node.className === 'meta facts').children.filter(node => node.href).map(node => node.textContent).join()),
      full: list.children.map(row => row.children.slice(2).map(node => node.textContent).join())};
  };
  const all = draw(['073400340', '073400341', '073400342']);
  assert.deepEqual([...all.heads], ['급여기준 Pembrolizumab']);
  assert.deepEqual([...all.brief], ['급여기준', '급여기준', '급여기준']);
  assert.deepEqual([...all.full], ['', '', '']);
  const some = draw(['073400340', '073400342']);
  assert.deepEqual([...some.heads], ['급여기준 Pembrolizumab (품목 2개에 연결)']);
  assert.deepEqual([...some.brief], ['급여기준', '', '급여기준']);
  const mixed = draw([], {a: ['가', 'criteria/a.html'], b: ['나', 'criteria/b.html']}, {'073400340': link, '073400341': ['b', 'x']});
  assert.deepEqual([...mixed.heads], []);
  assert.deepEqual([...mixed.brief], ['', '', '']);
  assert.deepEqual([...mixed.full], ['급여기준 가', '급여기준 나', '']);
});


test('price cards open only the permit assigned to their insurance code', () => {
  const {run} = page();
  const render = run('(row, index) => hiraProductRow(row, index)');
  const row = ['650500091', ...cardData.rows[0].slice(1)];
  const approved = {...cardData, permits: {'650500091': '199500497'}};
  const link = render(row, approved).children.at(-1).children[0];
  assert.equal(link.textContent, '식약처 허가 원문');
  assert.equal(link.getAttribute('aria-label'), `${row[1]} 식약처 허가 원문`);
  assert.equal(link.href, 'https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemDetail?itemSeq=199500497');
  for (const index of [cardData, {...cardData, permits: {'650500090': '199500497'}},
    {...cardData, permits: {'650500091': {item_seq: '199500497', status: 'conflict'}}}]) {
    assert.doesNotMatch(render(row, index).textContent, /식약처 허가 원문/);
  }
});


test('parity records a criterion destination separately from the permit destination', () => {
  const source = readFileSync(require.resolve('../eval/public_search_browser.js'), 'utf8');
  const criterion = runInNewContext(source + '\nrenderedHiraCriterion');
  const permit = {href: 'https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemDetail?itemSeq=199500497'};
  const covered = {href: 'criteria/example.html'};
  function card(links) {
    return {querySelector(selector) {
      const matches = selector === 'a[href^="criteria/"]' ? links.filter(link => link.href.startsWith('criteria/')) : links;
      return matches[0] ?? null;
    }};
  }
  assert.equal(criterion(card([permit])), null);
  assert.equal(criterion(card([permit, covered])), covered);
});


for (const mobile of [false, true]) {
  test(`멕쿨 leads with the named price and permit and folds archived rows at ${mobile ? 390 : 1280}`, async () => {
    const row = (code, name, coverage, group = 'injection') =>
      [code, name, '제조사', '193703BIJ', coverage, '', '20260101', '전문', '앰플', 'metoclopramide', group];
    const rows = [
      row('650500091', '멕쿨주(메토클로프라미드염산염)', '급여'),
      row('642701341', '맥페란주사액', '급여'),
      row('645104461', '가스트로메토주', '급여'),
      row('642701320', '맥페란정', '급여', 'oral'),
      ...Array.from({length: 32}, (_, i) => row(String(i).padStart(9, '0'),
        `이전 품목 ${i}`, i < 6 ? '비급여' : '삭제', i % 2 ? 'oral' : 'injection')),
    ];
    const products = lookupFixture({version: 1, aliases: {'멕쿨': 'metoclopramide'},
      names: {'멕쿨': ['650500091']}, rows, links: {}, criteria: {}});
    products.pin.content = 'search-products.json';
    const permit = {
      build: 'current', item_seq: [199500497], item_name: ['멕쿨주(메토클로프라미드염산염)'], content_group: [1],
      detail_version: ['v1'], revision_count: [0], entp_name: [0], main_item_ingr: [0], main_item_ingr_eng: [0],
      permit_date: [0], withdrawn: [0], dicts: {entp_name: ['제조사'], main_item_ingr: ['메토클로프라미드염산염수화물'],
        main_item_ingr_eng: ['Metoclopramide'], permit_date: ['19950408'], withdrawn: ['']},
    };
    const postings = Array.from({length: 81}, (_, i) => i);
    const {run, nodes} = page(`?q=${encodeURIComponent('멕쿨')}&date=20261206`, url => {
      if (url.startsWith('mfds/grams/')) return {build:'current', grams:{'멕쿨':postings}};
      if (url.startsWith('mfds/search-index')) return permit;
      return [];
    }, {}, {products, mobile});
    await ready(run);
    for (let i = 0; i < 400 && run("view.products.state==='loading'"); i++) await settled();
    assert.equal(run('view.products.state'), 'ready');
    const results = nodes.get('#results').children;
    assert.deepEqual(results.map(node => node.id), ['sec-criteria', 'sec-hira-products', 'sec-mfds', 'sec-hira-other']);
    const [status, price, licenses, other] = results;
    assert.equal(status.children.length, 2);
    assert.equal(status.children[0].textContent, '‘멕쿨’ → 성분명 ‘metoclopramide’');
    assert.match(status.children[1].children.at(-1).href, /admRulId=37382/);
    assert.equal(price.firstElementChild.textContent, '약가기준 품목 4개 · 삭제·비급여 32개');
    assert.match(nodes.get('#result-counts').textContent, /약가 4개/);
    assert.deepEqual(nodes.get('#result-counts').children.map(link=>link.href),['#sec-hira-products','#mfds-product']);
    const lead = price.children.find(node=>node.tagName==='ARTICLE');
    assert.match(lead.textContent, /멕쿨주.*보험코드 650500091/);
    assert.doesNotMatch(lead.textContent, /맥페란/);
    assert.equal(price.children[1].textContent, '현재 약가 목록 기준');
    const own = licenses.children.find(node => node.id === 'mfds-product').children[1].children[0];
    assert.match(own.textContent, /멕쿨주.*허가 1995-04-08/);
    const official = own.children.find(node => node.textContent === '식약처 허가 원문');
    assert.equal(official.href, 'https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemDetail?itemSeq=199500497');
    assert.match(official.getAttribute('aria-label'), /멕쿨주/);
    const archive = other.children.at(-1);
    assert.match(other.children[1].textContent, /맥페란주사액|가스트로메토주/);
    assert.match(other.children[2].textContent, /맥페란정/);
    assert.equal(archive.textContent, '삭제·비급여 품목 32개 보기');
    assert.equal(archive.children.length, 1);
    archive.open = true;
    archive.fire('toggle');
    const revealed = archive.children.slice(1).flatMap(group =>
      group.children.find(node => node.tagName === 'UL').children.map(item => item.textContent));
    assert.equal(revealed.length, 32);
    assert.ok(revealed.every(text => /급여구분 (삭제|비급여)/.test(text)));
  });

  test(`edoxaban keeps the criterion before price rows at ${mobile ? 390 : 1280}`, async () => {
    const products = lookupFixture({version: 1, aliases: {edoxaban: 'edoxaban'}, names: {edoxaban: []},
      rows: [['680900190', '릭시아나정15밀리그램', '', '123456ATB', '급여', '', '20260101', '', '정', 'edoxaban']],
      links: {}, criteria: {}});
    products.pin.content = 'search-products.json';
    const { run, nodes } = page('?q=edoxaban&date=20261206', url => url === 'search-index.json'
      ? [{...criterion, title: 'Edoxaban 경구제'}] : [], {}, {products, mobile});
    await ready(run);
    const results = nodes.get('#results').children;
    assert.deepEqual(results.slice(0, 2).map(node => node.id), ['sec-criteria', 'sec-hira-products']);
    assert.match(results[0].textContent, /Edoxaban 경구제/);
    assert.match(results[1].textContent, /릭시아나정/);
  });
}


test('a drug typed beside a cancer is searched by its ingredient, without opening the price list', async () => {
  const route = core.hiraProductRoute('키트루다');
  const bucket = lookupFixture({queries: {'키트루다': ['pembrolizumab', '키트루다', 'a'.repeat(64), ['073400340']]}, rows: [], links: {}, criteria: {}});
  const products = lookupFixture({version: 2, routes: {[route]: bucket.pin.dataset.sha256.slice(0, 32)}});
  products.pin.content = 'search-products.json';
  products.shards = true;
  const pinnedFetch = products.fetch;
  products.fetch = (url, options) => url.startsWith(`search-products/${route}.json`) ? bucket.fetch(url, options) : pinnedFetch(url, options);
  const regimen = (key, title, cancer) => ({...criterion, key, title, series: 'hira_onc', class_header: `항암요법 › 주요 암종별 항암요법 › 1. ${cancer}(Cancer)`});
  for (const query of ['폐암 키트루다', '키트루다 폐암 급여기준']) {
    const { run, calls } = page('', url => url === 'search-index.json' ? [
      regimen('hira_onc:1', 'durvalumab', '비소세포폐암'), regimen('hira_onc:2', 'pembrolizumab', '비소세포폐암'), regimen('hira_onc:3', 'pembrolizumab', '흑색종'),
    ] : [], {}, { products });
    await settled();
    commit(run, query);
    await ready(run);
    assert.equal(run("effectiveSearchTerms([view.query])[0]"), query.replace('키트루다', 'pembrolizumab').replace(' 급여기준', ''));
    assert.equal(run('readingNote()'), '‘키트루다’ → 성분명 ‘pembrolizumab’');
    assert.equal(calls.some(call => call.url.includes('search-products/groups/')), false);
    assert.equal(run("Boolean(document.getElementById('sec-hira-products'))"), false);
  }
});

test('a drug name spelled another way is read as its ingredient, alone and beside a cancer', async () => {
  const sound = '~' + core.soundKey('이매티닙'), route = core.hiraNameRoute(sound), group = lookupFixture({rows: [], links: {}, criteria: {}});
  const digest = group.pin.dataset.sha256;
  const bucket = lookupFixture({queries: {[sound]: ['imatinib', sound, digest, []]}, rows: [], links: {}, criteria: {}});
  const products = lookupFixture({version: 2, routes: {[route]: bucket.pin.dataset.sha256.slice(0, 32)}});
  products.pin.content = 'search-products.json';
  products.shards = true;
  const pinnedFetch = products.fetch;
  products.fetch = (url, options) => url.startsWith(`search-products/${route}.json`) ? bucket.fetch(url, options)
    : url.startsWith('search-products/groups/') ? group.fetch(url, options) : pinnedFetch(url, options);
  for (const [query, read] of [['이메티닙', 'imatinib'], ['백혈병 이메티닙', '백혈병 imatinib']]) {
    const { run } = page('', () => [], {}, { products });
    await settled();
    commit(run, query);
    await ready(run);
    assert.equal(run('effectiveSearchTerms([view.query])[0]'), read);
    assert.equal(run('readingNote()'), '‘이메티닙’ → 성분명 ‘imatinib’');
  }
});

test('a drug name beside a cancer and a treatment line is read without the filters', async () => {
  const { run } = page('', () => []);
  assert.deepEqual(['폐암 키트루다 1차', '키트루다', '폐암 키트루다'].map(query => run(`productNamed(${JSON.stringify(query)})`)), ['키트루다', '키트루다', '폐암 키트루다']);
});

const { createHash } = require('node:crypto');
const { join } = require('node:path');

function realPrices(site) {
  const manifest = 'search-products.json';
  const sha256 = createHash('sha256').update(readFileSync(join(site, manifest))).digest('hex');
  return {
    pin: { content: manifest, dataset: { sha256 } },
    shards: true,
    async fetch(url) {
      const bytes = readFileSync(join(site, url.split('?')[0]));
      return { ok: true, arrayBuffer: async () => Uint8Array.from(bytes).buffer };
    },
  };
}

const realSite = process.env.HIRA_ALIAS_TEST_SITE;
test('the browser reader selects the full named posting from the published shards', {skip: !realSite}, async () => {
  const {run} = page('', () => [], {}, {products:realPrices(realSite)});
  const cases = [
    ['미쎄라프리필드주100mcg/0.3ml',33,['645000750']],
    ['플루티폼흡입제125µg/5µg',6,['678000290','678000291']],
    ['잘라탄점안액50mcg/ml',66,['648900740','E00130201','E01890471']],
  ];
  for (const [query,count,codes] of cases) {
    const index = await run('hiraQuery(' + JSON.stringify(query) + ')');
    assert.ok(index, query);
    assert.deepEqual(Array.from(index.names[core.productQueryKey(query,index.aliases)]),codes);
    assert.equal(core.hiraProductResults(index,query).length,count);
  }
});

const targetRelease = process.env.TARGET_NAME_RELEASE_SITE;
const targetCoverage = require('./fixtures/target_name_coverage.json');
test('reviewed control queries keep the same published drug targets', {skip: !targetRelease}, async () => {
  const {run} = page('', () => [], {}, {products:realPrices(targetRelease)});
  const read = path => JSON.parse(readFileSync(join(targetRelease,path)));
  const index = read('targets/index.json');
  for (const {query,slugs,product_rows:count} of targetCoverage.controls) {
    const prices = core.hiraProductResults(await run(`hiraQuery(${JSON.stringify(query)})`),query);
    let matches = core.targetMatches(index,{},query);
    if (!matches.length && prices.length) {
      const [,rows] = core.hiraProductGroups(prices)[0];
      const shards = {};
      for (const row of rows.slice(0,24)) {
        const key = core.targetShard(row[0].toLowerCase());
        if (index.shards[key] && !Object.hasOwn(shards,key)) shards[key] = read(`targets/codes/${key}.json`);
      }
      const search = JSON.stringify({query,hiraRows:prices});
      matches = await run(`productTargets(${JSON.stringify(index)},${search},async key=>(${JSON.stringify(shards)})[key])`);
    }
    assert.deepEqual(Array.from(matches, match => match.path),slugs.map(slug => `targets/drug/${slug}.html`),query);
    assert.equal(prices.length,count,query);
  }
});

const fixtureRow = (code,name,coverage,group='drug',amount='447',applied='20261101') =>
  [code,name,'제조사','111501ATB',coverage,amount,applied,'전문','mL/앰플','성분',group];

async function pricePage(query, day, rows, named, mobile = false) {
  const stem = core.productQuery(query)[0];
  const products = lookupFixture({version: 1, aliases: {[stem]: '성분'},
    names: {[stem]: named}, rows, links: {}, criteria: {}});
  products.pin.content = 'search-products.json';
  const path = '?q='+encodeURIComponent(query)+'&date='+day;
  const data = page(path, () => [], {useDateController: true}, {products, mobile});
  await ready(data.run);
  return data;
}

const articles = node => node.children.filter(child=>child.tagName==='ARTICLE');
const shownRows = node => articles(node).flatMap(card =>
  card.children.find(child=>child.tagName==='UL').children);

test('an injection request shows its deleted versions before the tablets', async () => {
  const rows = [
    fixtureRow('650700070','넥시움정20밀리그람','급여','tablet'),
    fixtureRow('650700090','넥시움주','삭제','injection',''),
    fixtureRow('650700091','넥시움주_(42.5mg/1바이알)','삭제','injection',''),
  ];
  const {run} = await pricePage('넥시움주 20mg','20261206',rows,rows.map(row=>row[0]));
  const main = run("document.getElementById('sec-hira-products')");
  const other = run("document.getElementById('sec-hira-other')");
  assert.deepEqual(shownRows(main).map(row=>row.dataset.productCode),['650700090','650700091']);
  assert.ok(shownRows(main).every(row=>row.textContent.includes('급여구분 삭제')));
  assert.deepEqual(shownRows(other).map(row=>row.dataset.productCode),['650700070']);
  assert.match(main.textContent,/요청한 함량과 일치하는 약가 품목 확인 불가/);
});

for (const [code,day] of [['650500090','20181006'],['A04950021','20030101']]) {
  test('an exact deleted Mekul code stays visible at '+code, async () => {
    const row = fixtureRow(code,'멕쿨주','삭제','injection','',day);
    const {run} = await pricePage(code,'20261206',[row],[]);
    const main = run("document.getElementById('sec-hira-products')");
    assert.equal(main.firstElementChild.textContent,'약가기준 품목 1개 (삭제)');
    assert.equal(shownRows(main)[0].dataset.productCode,code);
    assert.match(shownRows(main)[0].textContent,new RegExp('급여구분 삭제.*적용일 '+core.dateLabel(day)));
    assert.ok(main.children.every(node=>node.tagName!=='DETAILS'));
  });
}

test('Mekul shows the snapshot amount and marks an earlier care date at 390', async () => {
  const row = fixtureRow('650500091','멕쿨주','급여');
  for (const [day,hidden] of [['20261031',false],['20261101',true]]) {
    const {run} = await pricePage('멕쿨',day,[row],[row[0]],true);
    const main = run("document.getElementById('sec-hira-products')");
    assert.equal(main.children[1].textContent,'현재 약가 목록 기준');
    const facts = shownRows(main)[0].children.find(node=>node.className==='meta facts');
    assert.match(facts.textContent,/447원.*적용일 2026-11-01/);
    const note = facts.children.at(-1);
    assert.match(note.textContent,/선택 진료일 약가 확인 불가/);
    assert.match(facts.textContent,/ 선택 진료일 약가 확인 불가$/);
    assert.equal(note.hidden,hidden);
  }
  const css = readFileSync(require.resolve('../drug_criteria/site/assets/search.css'),'utf8');
  assert.match(css,/\.criteria\s*>\s*\.meta\s*>\s*a\s*\{[^}]*word-break:\s*keep-all/);
});

for (const [query,variants,ids] of [
  ['뉴펙스듀오 5mg',['뉴펙스듀오정5mg/10mg_(1정)','뉴펙스듀오정5mg/20mg_(1정)'],['644308810','644308820']],
  ['릭시아나 45mg',['릭시아나정15밀리그램','릭시아나정30밀리그램','릭시아나정60밀리그램'],['680900190','680900180','680900200']],
]) {
  test('an unavailable full dose keeps all named price variants together for '+query,async()=>{
    const rows=variants.map((name,i)=>fixtureRow(ids[i],name,'급여'));
    rows.push(fixtureRow('640000101','비슷한 품목','급여'));
    const {run}=await pricePage(query,'20261206',rows,ids);
    const main=run("document.getElementById('sec-hira-products')");
    assert.equal(articles(main).length,1);
    assert.deepEqual(shownRows(main).map(row=>row.dataset.productCode).sort(),ids.slice().sort());
    assert.match(main.textContent,query.startsWith('뉴펙스듀오')?/복합제의 모든 함량을 입력/:/일치하는 약가 품목 확인 불가/);
    assert.equal(run('view.hiraNamed'),undefined);
  });
}

test('the file of names says the class of a product and its Korean name, as its products do', () => {
  const rows = [['1', '키트루다주_(1병)', '', 'X', '급여', '', '', '', '', 'pembrolizumab', '', '421'], ['2', '키트루다프리필드주', '', 'X', '삭제', '', '', '', '', 'pembrolizumab', '', '429']];
  for (const [phrase, known] of [['키트루다주', ['', ['421']]], ['Keytruda', ['키트루다', ['421']]]]) {
    const key = phrase.toLowerCase(), index = {aliases: {[key]: 'pembrolizumab'}, names: {[key]: ['1', '2']}, rows};
    assert.deepEqual(core.brandQuery({...index, rows: [], known}, phrase), core.brandQuery(index, phrase), phrase);
  }
  assert.equal(core.brandQuery({aliases: {a: 'b'}, names: {a: []}, rows: [], known: ['', []]}, 'a'), null);
});
