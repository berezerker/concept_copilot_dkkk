// Диалог с настоящим LLM и Excel на обезличенной книге.
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {readFileSync} = require('node:fs');
const {chromium} = require('playwright');

const [url, book, request, followup] = process.argv.slice(2);
if (![url, book, request, followup].every(Boolean)) {
  throw new Error('Usage: node verify_workbook_chat.cjs URL BOOK REQUEST FOLLOWUP');
}
const original = () => createHash('sha256').update(readFileSync(book)).digest('hex');

function parseEvents(text) {
  return text.trim().split(/\n\n+/).map(block => {
    const lines = block.split('\n');
    const type = lines.find(line => line.startsWith('event: '));
    const data = lines.find(line => line.startsWith('data: '));
    return type && data ? [type.slice(7), JSON.parse(data.slice(6))] : null;
  }).filter(Boolean);
}

async function main() {
  const hash = original();
  const browser = await chromium.launch({channel: 'chrome', headless: true});
  try {
    const width = Number(process.env.CF_UI_WIDTH || 1400);
    const page = await browser.newPage({viewport: {width, height: 920}});
    page.setDefaultTimeout(420000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.addInitScript(() => localStorage.setItem('cf_provider', 'openai'));
    await page.goto(url);
    const upload = page.waitForResponse(r => new URL(r.url()).pathname === '/api/upload');
    await page.locator('#file').setInputFiles(book);
    const response = await upload;
    assert.equal(response.status(), 200, await response.text());
    const {engine, card} = await response.json();
    assert.equal(engine, 'excel');
    await page.getByRole('heading', {name: 'Что хотите понять по этой модели?'}).waitFor();
    assert.ok(await page.locator('#q').isVisible());
    assert.equal(await page.locator('[data-stage], .scenario-builder').count(), 0);

    async function turn(action) {
      const reply = page.waitForResponse(r => new URL(r.url()).pathname === '/api/chat', {timeout: 420000});
      await action();
      const received = await reply;
      assert.equal(received.status(), 200, await received.text());
      const events = parseEvents(await received.text());
      const last = page.locator('.dialogue-run').last();
      await last.locator('.run-head > span:first-child').filter({hasText:/Готово|Требует внимания|Жду уточнения/}).waitFor();
      assert.deepEqual(events.filter(([kind]) => kind === 'error'), []);
      return {events, last};
    }
    function send(text) {
      return turn(async () => {
        await page.locator('#q').fill(text);
        await page.locator('#send').click();
      });
    }
    function runFrom({events}) {
      const answer = events.find(([kind]) => kind === 'answer')?.[1];
      assert.equal(answer?.complete, true, answer?.text);
      const measured = events.filter(([kind]) => kind === 'verified_scenario').at(-1)?.[1];
      assert.equal(measured?.rollback_verified, true);
      return measured;
    }

    let first = await send(request);
    const pause = first.events.find(([kind]) => kind === 'clarification')?.[1];
    if (process.env.CF_EXPECT_CHOICE === '1') assert.ok(pause?.options.length >= 2);
    if (pause) {
      assert.equal(first.events.some(([kind]) => kind === 'verified_scenario'), false);
      assert.ok(pause.options.length, pause.question);
      first = await turn(() => first.last.locator('.choice-list button').first().click());
    }
    const base = runFrom(first);
    if (process.env.CF_EXPECT_AMOUNT) {
      assert.equal(base.inputs[0].requested_change, Number(process.env.CF_EXPECT_AMOUNT));
    }
    const evidence = first.last.locator('[data-verified-run]').last();
    await evidence.locator('summary').first().click();
    await evidence.locator('.source-link').first().click();
    await page.locator('.source-content pre').waitFor();
    await page.getByRole('button', {name: 'Закрыть', exact: true}).click();
    assert.equal(await page.locator('#wrap').evaluate(node => node.scrollWidth > node.clientWidth + 1), false);

    const changed = runFrom(await send(followup));
    assert.notEqual(base.plan_id, changed.plan_id);
    assert.deepEqual(changed.inputs.map(item => item.source), base.inputs.map(item => item.source));
    assert.deepEqual(changed.metrics.map(item => item.target), base.metrics.map(item => item.target));
    assert.notEqual(changed.combined.inputs[0].after, base.combined.inputs[0].after);
    if (process.env.CF_EXPECT_FOLLOWUP) {
      assert.equal(changed.inputs[0].requested_change, Number(process.env.CF_EXPECT_FOLLOWUP));
    }
    const draft = await send('Собери черновик кредитного заключения в Word по последнему сценарию.');
    const document = draft.events.find(([kind]) => kind === 'credit_document')?.[1];
    assert.equal(document?.plan_id, changed.plan_id);
    assert.match(document.markdown, /Откат Excel подтверждён/);
    const downloading = page.waitForEvent('download');
    await draft.last.getByRole('button', {name: 'Скачать Word'}).click();
    assert.match((await downloading).suggestedFilename(), /\.docx$/);
    assert.deepEqual(errors, []);
    if (process.env.CF_UI_SCREENSHOT) await page.screenshot({path: process.env.CF_UI_SCREENSHOT});
    console.log(JSON.stringify({status: 'PASS', sheets: card.sheets_total, clarified: Boolean(pause),
      inputs: base.inputs.map(item => item.source), targets: base.metrics.map(item => item.target),
      before: base.metrics[0].before, after: base.combined.metrics[0].after,
      after_revision: changed.combined.metrics[0].after, verified_rollback: true, word: true}));
  } finally {
    await browser.close();
    assert.equal(original(), hash, 'Исходная книга изменилась');
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
