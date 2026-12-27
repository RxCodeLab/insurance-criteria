const {existsSync, readFileSync} = require('node:fs');
const {createHash} = require('node:crypto');
const {dirname,join} = require('node:path');
const {runInNewContext} = require('node:vm');
const SearchCore = require('../../../drug_criteria/site/assets/search-core.js');
const {checkedLookup} = SearchCore;
const {checkedResponseOrigins, responseRequestGate} = require('./request-gate.js');
const {datedResponse, responseDirectEvidence, responseFromPublished} = require('./search-response-full.js')(SearchCore);
const dates = require('../../../drug_criteria/site/assets/coverage-date.js');
const grammar = runInNewContext(readFileSync(require.resolve('./search-grammar.js'), 'utf8') +
    '\n({casefold: responseCasefold, codeInterpreter: responseCodeInterpreter})');
const facets = runInNewContext(readFileSync(require.resolve('../../../drug_criteria/site/assets/search-ui/filters.js'), 'utf8') +
    '\ncriterionFacets');

const {spec, site, cases} = JSON.parse(readFileSync(0, 'utf8'));
const lookup = site ? checkedLookup(JSON.parse(readFileSync(site, 'utf8'))) : null;
const coverageFile = site && join(dirname(site), 'coverage/phase1.json');
const coverage = coverageFile && existsSync(coverageFile) ? JSON.parse(readFileSync(coverageFile, 'utf8')) : {};
if (lookup) lookup.response_spec = spec;
if (lookup && coverage.response_origins_sha256) {
    const raw = readFileSync(join(dirname(site), 'coverage/search-response-origins.json'));
    if (createHash('sha256').update(raw).digest('hex') !== coverage.response_origins_sha256) throw new Error('Origins checksum mismatch');
    lookup.response_origins = checkedResponseOrigins(JSON.parse(raw));
}
const responseSpec = spec;
const hash = value => Promise.resolve(createHash('sha256').update(value).digest('hex'));
const indices = new Map();
const results = cases.map(async test => {
    if (test.index_path) {
        if (!indices.has(test.index_path)) indices.set(test.index_path, readFileSync(test.index_path));
        const {response} = await responseFromPublished(test.request, indices.get(test.index_path), test.coverage,
            lookup, dates, grammar, hash, facets);
        return response;
    }
    if (test.trusted) {
        const candidates = await responseDirectEvidence(test.request, test.trusted, responseSpec, grammar, hash);
        return datedResponse(test.request, {...test.trusted, candidates}, responseSpec, dates);
    }
    if (!test.deliveries) return datedResponse(test.request, test.evidence, responseSpec, dates);
    const gate = responseRequestGate();
    const byGeneration = new Map(test.deliveries.map(delivery => [delivery.request.generation, delivery.request]));
    let current;
    for (let generation = 1; generation <= test.request.generation; generation++) {
        current = gate.submit(byGeneration.get(generation) ?? test.request);
    }
    return test.deliveries.map(delivery => ({
        accepted: gate.accepts(delivery.request, current),
        response: datedResponse(delivery.request, delivery.evidence, responseSpec, dates),
    }));
});
Promise.all(results).then(value => process.stdout.write(JSON.stringify(value)), error => {
    console.error(error);
    process.exitCode = 1;
});
