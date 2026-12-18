const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');

const load = (...parts) => JSON.parse(readFileSync(join(__dirname, '..', ...parts), 'utf8'));
const spec = load('drug_criteria', 'contracts', 'ranking_spec.json');
const terms = load('drug_criteria', 'contracts', 'quantity_terms.json');
const examples = load('tests', 'fixtures', 'response', 'portable_grammar.json');
const normalization = spec.normalization;
const classes = normalization.regex_classes;
const patterns = terms.patterns;
const tables = spec.checker_tables;
const expand = (template, parts) => Object.entries(parts).reduce(
    (result, [name, value]) => result.replaceAll('{' + name + '}', () => value), template);
const expandClasses = (template, parts = {}) => expand(template, {...classes, ...parts});
const literal = (terms, caseVariants = null) => [...terms].sort((a, b) => b.length - a.length || (a < b ? -1 : a > b ? 1 : 0))
    .map(term => Array.from(term, char => {
        if (caseVariants && caseVariants[char]) return '[' + caseVariants[char] + ']';
        if (caseVariants && /^[a-z]$/i.test(char)) return '[' + char.toLowerCase() + char.toUpperCase() + ']';
        return '\\^$.*+?()[]{}|'.includes(char) ? '\\' + char : char;
    }).join('')).join('|');

function codeInterpreter() {
    const p = normalization.code_patterns;
    const prefix = expand(p.prefix, {prefixes: normalization.code_procedure_prefixes});
    const letter = expand(p.letter, {letters: normalization.code_procedure_letters});
    const particles = literal(normalization.code_particles);
    const subitem = expand(p.subitem, {letter});
    const range = expand(normalization.code_procedure_range, {prefix});
    const end = expandClasses(normalization.code_token_end, {range});
    const note = literal([normalization.code_procedure_note]);
    const hyphen_letter = expand(normalization.code_procedure_hyphen_letter, {letter, subitem, note, particles, end});
    const suffix = expand(p.suffix, {letter, note, subitem, hyphen_letter});
    const product = [...normalization.code_product_query_formats, ...tables.code_formats.map(entry => entry[1])]
        .map(pattern => pattern.toLowerCase()).join('|');
    const leading = expandClasses(p.leading);
    const token = new RegExp(expand(p.token, {leading, prefix, suffix, product, particles, end}), 'gu');
    const compare = new RegExp(expand(normalization.code_procedure_compare_hyphen, {prefix, letter}), 'u');
    const normalize = value => Array.from(value.normalize('NFKC').toLowerCase(),
        char => normalization.code_hyphens.includes(char) ? '-' : char).join('');
    const canonical = code => code.replace(compare, (...match) =>
        normalization.code_procedure_compare_groups.map(group => match[group]).join(''));
    const parse = value => Array.from(normalize(value).matchAll(token), match => match.groups.code);
    return {parse, has: (value, assignment) => parse(value).some(code => canonical(code) === canonical(normalize(assignment)))};
}

function quantityInterpreter() {
    const leading = expandClasses(patterns.leading);
    const word_end = expandClasses(patterns.word_end);
    const decimal = terms.number_pattern;
    const number = expand(patterns.number, {decimal});
    const range = expandClasses(patterns.range, {number});
    const number_start = terms.number_start;
    const exclusions = literal(terms.comparison_exclusions);
    const markerNames = new Set([...terms.comparison_markers, ...Object.keys(terms.comparators), ...terms.unclassified_comparators]);
    const markers = literal(markerNames);
    const forms = Object.values(terms.comparator_forms).map(pattern => expandClasses(pattern));
    const known = [...forms, literal([...Object.keys(terms.comparators), ...terms.unclassified_comparators])].join('|');
    const comparison_prefix = literal(Object.keys(terms.comparator_prefixes));
    const bracket_prefix = literal(new Set([...Object.keys(terms.comparators), ...Object.keys(terms.comparator_prefixes)]));
    const prefix_comparator = expandClasses(patterns.prefix_comparator, {comparison_prefix, bracket_prefix});
    const comparisonPattern = group => expandClasses(
        patterns.comparator.replace('group_name', group).replace('open_name', group + '_open').replace('close_name', group + '_close'),
        {objects: literal(terms.comparator_object_particles), known, exclusions, comparator_suffix: terms.comparator_suffix});
    const comparator = comparisonPattern('comparator');
    const comparator_after = comparisonPattern('comparator_after');
    const particle = expand(patterns.particle, {particles: literal(tables.unit_particles.filter(term => !markerNames.has(term)))});
    const units = literal([...terms.quantity_units, terms.calendar_unit], terms.unit_case_variants);
    const per = literal(terms.denominators, terms.unit_case_variants);
    const periodMarkers = (table, prefix) => Object.entries(table).map(([name, options]) =>
        expand(patterns.period_marker, {group: prefix + '_' + name, alternatives: options.join('|')})).join('|');
    const prefix_period = periodMarkers(terms.periods, 'before');
    const periods = expandClasses(patterns.bare_period, {periods: prefix_period, bare: periodMarkers(terms.bare_count_periods, 'bare')});
    const denominator = expandClasses(patterns.denominator, {per});
    const prefix = expandClasses(patterns.prefix, {leading, denominator, periods, modifier: literal(terms.modifiers), prefix_comparator});
    const suffix = expandClasses(patterns.suffix, {suffix_periods: periodMarkers(terms.suffix_periods, 'after'), per, word_end});
    const quantity_end = expand(patterns.quantity_end, {word_end, markers});
    const phrase = new RegExp(expandClasses(patterns.phrase, {prefix, number_start, range, number, units, comparator, particle,
        quantity_end, suffix, comparator_after}), 'dgu');
    const symbol = new RegExp(patterns.symbol_prefix, 'u');
    const symbol_prefix = literal(Object.keys(terms.comparator_prefixes).filter(marker => symbol.test(marker)));
    const unitless = new RegExp(expandClasses(patterns.unitless, {symbol_prefix, number_start, decimal, word_end}), 'dgu');
    const standalone = new RegExp(expandClasses(patterns.standalone_period, {leading, prefix_period, word_end}), 'gu');
    const boundaries = new RegExp(patterns.clause_boundary, 'gu');
    const scan = new RegExp(expand(terms.comparison_scan, {exclusions, markers, negations: literal(terms.comparison_negations)}), 'gu');
    const numberOnly = new RegExp('^(?:' + decimal + ')$', 'u');
    const formPatterns = Object.entries(terms.comparator_forms).map(([value, pattern]) =>
        [value, new RegExp('^(?:' + expandClasses(pattern) + ')$', 'u')]);
    const period = (groups, position) => Object.keys(terms.periods).find(name => groups[position + '_' + name]) || null;
    const denom = value => terms.denominator_aliases[value] || value || null;
    return text => {
        const cuts = Array.from(text.matchAll(boundaries), m => m.index + m[0].length);
        const clause = position => cuts.filter(end => end <= position).length;
        const markersByClause = Array.from(text.matchAll(scan)).filter(m => m.groups.marker || m.groups.negation);
        const withUnits = Array.from(text.matchAll(phrase));
        const positions = new Set(withUnits.map(m => m.indices.groups.count[0]));
        const matches = [...withUnits, ...Array.from(text.matchAll(unitless)).filter(m => !positions.has(m.indices.groups.count[0]))]
            .sort((a,b) => a.index - b.index);
        let used = 0;
        const results = [];
        function addPeriods(end) {
            for (const found of text.matchAll(standalone)) {
                if (found.index >= used && found.index + found[0].length <= end)
                    results.push([found[0], {count: null, unit: null, per: null, period: period(found.groups, 'before')}]);
            }
        }
        for (const m of matches) {
            addPeriods(m.index);
            used = m.index + m[0].length;
            const group = m.groups;
            const before = period(group, 'before') || period(group, 'bare');
            const after = period(group, 'after');
            const perBefore = denom(group.per);
            const perAfter = denom(group.per_after);
            const candidates = ['comparator_prefix', 'comparator_prefix_bracket', 'comparator', 'comparator_after'].filter(key => group[key]);
            const inClause = markersByClause.filter(marker => clause(marker.index) === clause(m.indices.groups.count[0]));
            let value = null;
            let classified = candidates.length === 0 && inClause.length === 0;
            if (candidates.length === 1 && inClause.length) {
                const name = candidates[0];
                const marker = group[name];
                const [start, end] = m.indices.groups[name];
                if (name === 'comparator_prefix') value = terms.comparator_prefixes[marker];
                else if (name === 'comparator_prefix_bracket') value = terms.comparator_prefixes[marker] || terms.comparators[marker];
                else if (!symbol.test(marker)) value = formPatterns.find(([,pattern]) => pattern.test(marker))?.[0] || terms.comparators[marker];
                const opener = group[name + '_open'];
                classified = !!value && (!opener || terms.comparator_brackets[opener] === group[name + '_close'])
                    && inClause.every(found => found.index >= start && found.index + found[0].length <= end);
            }
            let parts = null;
            if (classified && group.unit !== terms.calendar_unit && numberOnly.test(group.count)
                && !(before && after && before !== after) && !(perBefore && perAfter && perBefore !== perAfter)) {
                parts = {count: group.count.replaceAll(',', ''), unit: group.unit.toLowerCase().replaceAll('µ', 'μ'),
                    per: perBefore || perAfter, period: before || after};
                if (value) parts.comparator = value;
            }
            results.push([m[0].trim(), parts]);
        }
        addPeriods(text.length);
        return results;
    };
}

test('all stored regexes compile in the shared Unicode dialect', () => {
    const candidates = [
        ...Object.values(normalization.regex_classes), ...Object.values(normalization.code_patterns),
        ...Object.entries(normalization).filter(([key, value]) => typeof value === 'string'
            && (key === 'code_token_end' || (key.startsWith('code_procedure_') && ['range','hyphen_letter','compare_hyphen'].some(kind => key.endsWith(kind)))))
            .map(([,value]) => value),
        ...normalization.code_product_query_formats, ...tables.code_formats.map(row => row[1]),
        ...Object.values(tables.role_fields), ...Object.values(tables.branch_patterns),
        tables.branch_article, tables.branch_composite, tables.branch_enumerator,
        terms.number_pattern, terms.number_start, terms.comparator_suffix, terms.comparison_scan,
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
    const codes = codeInterpreter();
    const quantities = quantityInterpreter();
    for (const [text, expected, assignments] of examples.codes) {
        assert.deepEqual(codes.parse(text), expected, text);
        for (const [assignment, allowed] of assignments) assert.equal(codes.has(text, assignment), allowed, text);
    }
    for (const [text, expected] of examples.quantities) {
        assert.deepEqual(quantities(text), expected, text);
    }
    for (const [name, text, expected] of examples.checker) {
        const match = new RegExp(expandClasses(tables[name]), name === 'branch_article' ? 'mu' : 'u').exec(text);
        assert.equal(match?.[0] || null, expected, text);
    }
});
