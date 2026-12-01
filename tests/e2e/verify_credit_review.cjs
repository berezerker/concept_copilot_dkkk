// Проверка API кредитного анализа на обезличенной модели в Microsoft Excel.
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {basename} = require('node:path');
const {readFileSync} = require('node:fs');

const [url, book, firstPeriod, secondPeriod, input, inputPeriod] = process.argv.slice(2);
if (![url, book, firstPeriod, secondPeriod, input, inputPeriod].every(Boolean)) {
  throw new Error('Usage: node verify_credit_review.cjs URL BOOK PERIOD_A PERIOD_B INPUT_A1 INPUT_PERIOD');
}
const digest = () => createHash('sha256').update(readFileSync(book)).digest('hex');

async function call(path, data) {
  const options = {signal: AbortSignal.timeout(180000)};
  if (data instanceof FormData) Object.assign(options, {method: 'POST', body: data});
  else if (data !== undefined) Object.assign(options, {method: 'POST', body: JSON.stringify(data),
    headers: {'Content-Type': 'application/json'}});
  const response = await fetch(new URL(path, url), options);
  if (!response.ok) throw new Error(path + ' · ' + response.status + ' · ' + await response.text());
  return response;
}

async function json(path, data) {
  return (await call(path, data)).json();
}

async function main() {
  const original = digest();
  try {
    const form = new FormData();
    form.set('file', new Blob([readFileSync(book)]), basename(book));
    const upload = await json('/api/upload', form);
    assert.equal(upload.engine, 'excel');
    const review = '/api/credit-review/' + upload.session_id;
    const scenarios = '/api/excel-scenarios/' + upload.session_id;
    const model = await json(review);
    assert.ok(model.checks.length);
    assert.equal(model.confirmed_covenant, null);
    const file_hash = model.model.file_hash;
    const profiles = await json(review + '/profiles', {
      file_hash, profiles: model.profiles.filter(item => item.included).map(item => item.id),
    });
    assert.ok(profiles.profiles.filter(item => item.included).every(item => item.status === 'confirmed'));
    const rules = await json(review + '/checks/debt_schedule', {
      file_hash, applies: false, source: 'Тестовое исключение',
    });
    assert.equal(rules.checks.find(item => item.id === 'debt_schedule').status, 'not_applicable');

    const template = model.reconciliations.find(item => item.id === 'ebitda');
    const arithmetic = await json(review + '/reconcile', {
      file_hash, definition: 'ebitda', period: firstPeriod, sign: 1, tolerance: 0.01,
      source: 'Тест: EBIT плюс амортизация', comparable_basis: true,
      refs: template.periods[firstPeriod].map(item => item.ref),
    });
    assert.equal(arithmetic.actual, arithmetic.evidence[0].value);
    assert.equal(arithmetic.calculated, arithmetic.evidence[1].value + arithmetic.evidence[2].value);
    assert.equal((await json(review + '/covenant')).status, 'confirmation_required');
    const metric = model.covenants.find(item => item.id === 'dscr');
    const binding = metric.bindings.find(row => row.periods.includes(firstPeriod) && row.periods.includes(secondPeriod));
    assert.ok(binding);
    const source = 'Тестовое условие сделки, пункт 5.2';
    const rule = await json(review + '/covenant', {
      file_hash, metric: metric.id, sheet: binding.sheet, row: binding.row,
      op: '>=', threshold: 1.2, source, periods: [firstPeriod, secondPeriod],
    });
    const base = await json(review + '/covenant');
    assert.equal(base.series.length, 2);
    assert.equal(base.rule.source, source);

    const op = process.env.CF_SHOCK_OP || 'pct';
    const amount = Number(process.env.CF_SHOCK_AMOUNT || '-10');
    const plan = await json(scenarios + '/prepare', {
      shocks: [{source: input, source_period: inputPeriod, op, value: amount,
        ...(op === 'pp' && {percent_scale: 'fraction'})}],
      metrics: rule.targets.map(target => ({target})),
      experiment_reason: 'Проверить отклик выбранных периодов при изменении входа',
    });
    const result = await json(scenarios + '/execute', {plan_id: plan.plan_id});
    assert.equal(result.rollback_verified, true);
    const draft = await json(review + '/conclusion?plan_id=' + plan.plan_id);
    const observed = draft.run.combined.inputs[0];
    if (op === 'pp') assert.ok(Math.abs(observed.achieved_pp - amount) < 1e-9);
    else if (op === 'set') assert.equal(observed.after, amount);
    else assert.ok(Math.abs(observed.achieved_pct - amount) < 1e-9);
    assert.deepEqual(draft.covenant.series.map(x => x.ref), base.series.map(x => x.ref));
    for (const period of draft.covenant.series) assert.equal(period.headroom, period.after - 1.2);
    assert.match(draft.markdown, /Откат Excel подтверждён/);
    assert.ok(draft.markdown.includes(source));
    const download = await call('/api/docx', {markdown: draft.markdown, filename: 'Тест.docx'});
    assert.equal(Buffer.from(await download.arrayBuffer()).subarray(0, 2).toString(), 'PK');
    console.log(JSON.stringify({status: 'PASS', sheets: model.model.sheets, covenant: draft.covenant.status,
      periods: draft.covenant.series.map(item => item.period), op, rollback: true}));
  } finally {
    assert.equal(digest(), original, 'Исходная книга изменилась');
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
