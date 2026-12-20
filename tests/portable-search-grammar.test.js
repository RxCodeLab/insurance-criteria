const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');

const load = (...parts) => JSON.parse(readFileSync(join(__dirname, '..', ...parts), 'utf8'));
const spec = load('drug_criteria', 'contracts', 'ranking_spec.json');
const terms = load('drug_criteria', 'contracts', 'quantity_terms.json');
const examples = load('tests', 'fixtures', 'response', 'portable_grammar.json');
const {runInNewContext} = require('node:vm');
const context = {Array, Object, Set};
runInNewContext(readFileSync(join(__dirname, 'fixtures/response/search-grammar.js'), 'utf8')
    + '\nObject.assign(globalThis, {responseCodeInterpreter, responseQuantityInterpreter, responseExpand});', context);
const {responseCodeInterpreter, responseQuantityInterpreter, responseExpand} = context;
const normalization = spec.normalization;
const classes = normalization.regex_classes;
const tables = spec.checker_tables;

test('all stored regexes compile in the shared Unicode dialect', () => {
    const candidates = [
        ...Object.values(normalization.regex_classes), ...Object.values(normalization.code_patterns),
        ...Object.entries(normalization).filter(([key, value]) => typeof value === 'string'
            && (key === 'code_token_end' || (key.startsWith('code_procedure_') && ['range','hyphen_letter','compare_hyphen'].some(kind => key.endsWith(kind)))))
            .map(([,value]) => value),
        ...normalization.code_product_query_formats, ...tables.code_formats.map(row => row[1]),
        ...Object.values(tables.role_fields), ...Object.values(tables.branch_patterns),
        tables.branch_article, tables.branch_composite, tables.branch_enumerator,
        terms.number_pattern, terms.number_start, terms.comparator_suffix,
        ...Object.values(terms.patterns), ...Object.values(terms.comparator_forms),
        ...Object.values(terms.periods).flat(), ...Object.values(terms.suffix_periods).flat(),
    ];
    for (const pattern of candidates) {
        assert.doesNotMatch(pattern, /\(\?(?:[aiLmsux-]+[:)]|P<|>)|[+*?]\+/u);
        const expanded = pattern.replace(/\{[a-z_]+\}/gu, 'fixture');
        assert.doesNotThrow(() => new RegExp(expanded, 'u'), pattern);
    }
});

test('shared code and quantity examples match the Python contract', () => {
    const codes = responseCodeInterpreter(spec);
    const quantities = responseQuantityInterpreter(spec, terms);
    for (const [text, expected, assignments] of examples.codes) {
        assert.deepEqual(codes.parse(text), expected, text);
        for (const [assignment, allowed] of assignments) assert.equal(codes.has(text, assignment), allowed, text);
    }
    for (const [text, expected] of examples.quantities) {
        assert.deepEqual(JSON.parse(JSON.stringify(quantities(text))), expected, text);
    }
    for (const [text, forbidden] of examples.withheld_quantities) {
        const results = quantities(text).flatMap(([, value]) => value ? [value] : []);
        for (const [count, unit] of forbidden)
            assert.ok(!results.some(value => value.count === count && value.unit === unit), text);
    }
    for (const [name, text, expected] of examples.checker) {
        const match = new RegExp(responseExpand(tables[name], classes), 'u').exec(text);
        assert.equal(match?.[0] || null, expected, text);
    }
});
