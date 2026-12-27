const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const SearchCore = require('../drug_criteria/site/assets/search-core.js');
const {checkedResponseOrigins} = require('../tests/fixtures/response/request-gate.js');
const dates = require('../drug_criteria/site/assets/coverage-date.js');

const {site, days} = JSON.parse(readFileSync(0, 'utf8'));
const read = name => JSON.parse(readFileSync(join(site, name), 'utf8'));
const records = read('search-index.json');
const coverage = read('coverage/phase1.json');
const lookup = SearchCore.checkedLookup(read('search-lookup.json'));
const origins = checkedResponseOrigins(read('coverage/search-response-origins.json'));
const result = {};
for (const day of days) {
  const {states, empty} = SearchCore.publishedDatedStates(records, origins, coverage, coverage.response_spec, dates, day);
  result[day] = {states: Object.fromEntries([...states].sort((a, b) => a[0] - b[0])
    .map(([index, value]) => [String(index), [value.state, value.label]])), empty};
}
process.stdout.write(JSON.stringify(result));
