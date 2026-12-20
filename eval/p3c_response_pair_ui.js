const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {createHash} = require('node:crypto');
const {page, settled} = require('../tests/search-ui-helpers.js');

const {site, cases} = JSON.parse(readFileSync(0, 'utf8'));
const bytes = name => new Uint8Array(readFileSync(join(site, name)));
const digest = value => createHash('sha256').update(value).digest('hex');
const index = bytes('search-index.json'), scope = bytes('coverage/phase1.json');
const lookupBytes = bytes('search-lookup.json'), origins = bytes('coverage/search-response-origins.json');
const settledCode = 'typeof view!=="undefined"&&view&&data.coverage.state==="ready"&&data.criteria.state==="ready"&&' +
  'data.lookup?.state!=="loading"&&(!responsePin||!["loading",undefined,null].includes(activeDatedResponse?.state))';

async function lane(item, dated) {
  let selected = item.date;
  const coverage = {controller: {current: () => selected, select: value => { selected = value }, refreshLinks() {}, paintState() {}},
    pin: {content: 'coverage/phase1.json', dataset: {sha256: digest(scope)}},
    fetch: async () => ({ok: true, arrayBuffer: async () => scope.slice().buffer})};
  const lookup = {pin: {content: 'search-lookup.json', dataset: {sha256: digest(lookupBytes)}},
    fetch: async () => ({ok: true, arrayBuffer: async () => lookupBytes.slice().buffer})};
  const params = new URLSearchParams({q: item.query, date: item.date, ...item.filters});
  const {run} = page('?' + params, () => [], coverage,
    {filters: true, lookup, criteriaIndex: index, responseOrigins: origins, responseDefault: dated});
  for (let attempt = 0; attempt < 4000 && !run(settledCode); attempt++) await settled();
  if (!run(settledCode)) return {error: run('JSON.stringify([typeof view,typeof view!=="undefined"&&!!view,data.coverage.state,data.criteria.state,data.lookup?.state])')};
  return {
    groups: JSON.parse(run('JSON.stringify((view.criteria||[]).map(g=>[g.tier,g[0].key,careState(g[0]),[...g].map(r=>[r.sequence,careState(r)])]))')),
    state: JSON.parse(run('JSON.stringify(activeDatedResponse?.state??null)')),
  };
}

(async () => {
  const result = {};
  for (const item of cases) result[item.id] = {legacy: await lane(item, false), dated: await lane(item, true)};
  process.stdout.write(JSON.stringify(result));
})();
