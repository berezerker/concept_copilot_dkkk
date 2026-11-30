/* Диалог по книге и подтверждённые результаты рядом с ответом агента. */
let activeQuestion;

function resetWorkbookDialogue() {
  activeQuestion = null;
  $('#q').value = '';
  $('#q').style.height = '';
}

function showWorkbookIntro(upload) {
  const {manifest, card, engine} = upload;
  $('#bookStrip').hidden = false;
  $('#bookName').textContent = card.file;
  $('#bookStatus').textContent = [
    card.sheets_total + ' листов',
    manifest.model.forecast_start ? 'Прогноз с ' + manifest.model.forecast_start : '',
    engine === 'excel' ? 'Excel подключён' : 'Открыта для анализа',
  ].filter(Boolean).join(' · ');

  const sets = manifest.scenario_sets.filter(item => item.verified).flatMap(item => item.active);
  const intro = el(`<section class="workbook-intro">
    <h2>Что хотите понять по этой модели?</h2>
    <p>Я изучил структуру книги. Могу объяснить, как считается показатель, проверить модель или пересчитать ваш сценарий.</p>
    ${sets.length ? '<p>Проверенные активные наборы допущений: ' + sets.map(esc).join(', ') + '.</p>' : ''}
    <div class="prompt-examples"></div>
  </section>`);
  const examples = intro.querySelector('.prompt-examples');
  for (const [label, prompt] of [
    ['Разобраться в модели', 'Объясни, как устроена эта модель и от каких допущений зависит прогноз. Покажи главные связи и где их проверить.'],
    ['Найти риски модели', 'Что в этой модели стоит проверить в первую очередь? Используй отрасль и тип модели, где они подтверждаются книгой.'],
  ]) {
    const button = el('<button type="button" class="btn"></button>');
    button.textContent = label;
    button.onclick = () => { if (!running) submitWorkbookMessage(prompt); };
    examples.append(button);
  }
  add(intro);
}

function showClarification(data, ctx) {
  finishClarification();
  const card = el(`<div class="clarification"><strong>${esc(data.question)}</strong>
    <div class="choice-list"></div><p class="kv">Можно ответить в поле сообщения.</p></div>`);
  const choices = card.querySelector('.choice-list');
  data.options.forEach((item, index) => {
    const button = el(`<button type="button" class="btn">${esc(item.label)}
      ${item.detail || item.refs.length ? '<small>' + [item.detail, ...item.refs].filter(Boolean).map(esc).join(' · ') + '</small>' : ''}</button>`);
    button.onclick = () => submitWorkbookMessage(item.label, {question_id: data.id, option: index});
    choices.append(button);
  });
  activeQuestion = card;
  ctx.waiting = true;
  add(card, ctx.body);
}

function finishClarification() {
  if (!activeQuestion) return;
  activeQuestion.querySelectorAll('button').forEach(button => { button.disabled = true; });
  activeQuestion.querySelector('.kv').textContent = 'Ответ в диалоге';
  activeQuestion = null;
}

function linkWorkbookSources(root, sid) {
  for (const code of root.querySelectorAll('code')) {
    const ref = code.textContent.trim();
    if (!/^(?:'(?:[^']|'')+'|[^!]+)!\$?[A-Za-z]{1,3}\$?\d{1,7}$/.test(ref)) continue;
    const button = el('<button type="button" class="source-link"></button>');
    button.textContent = ref;
    button.title = 'Посмотреть ячейку в загруженной книге';
    button.onclick = () => openWorkbookSource(sid, ref);
    code.replaceChildren(button);
  }
}

async function openWorkbookSource(sid, ref) {
  if (sid !== SID) return;
  const panel = modal('Ячейка модели', '<div class="source-content" role="status">Читаю источник…</div>', 'Закрыть', () => {});
  panel.querySelector('[data-k=cancel]').hidden = true;
  const body = panel.querySelector('.source-content');
  try {
    const source = await workbookRequest('/api/workbook-source/' + sid + '?ref=' + encodeURIComponent(ref));
    body.innerHTML = `<b>${esc(source.label || source.ref)}</b>
      <p><code>${esc(source.ref)}</code>${source.period ? ' · ' + esc(source.period) : ''}</p>
      ${source.value == null ? '' : '<p>Значение при загрузке · <b>' + fmt(source.value) + '</b> ' + esc(source.unit) + '</p>'}
      ${source.formula ? '<pre>' + esc(source.formula) + '</pre>' : ''}`;
  } catch (error) { body.textContent = error.message; }
}

function showVerifiedScenario(data, ctx) {
  if (data.rollback_verified !== true || data.phase !== 'verified') return;
  const evidence = el(`<details class="scenario-evidence" data-verified-run="${esc(data.plan_id)}">
    <summary>Расчёт Excel · откат подтверждён</summary>
    <div class="table-scroll">${scenarioOutcome(data)}</div>
    ${data.formula_paths?.length ? `<details><summary>Связи по формулам</summary><ul>
      ${data.formula_paths.map(path => '<li>' + path.cells.map(ref => '<code>' + esc(ref) + '</code>').join(' → ') + '</li>').join('')}
    </ul></details>` : ''}
  </details>`);
  linkWorkbookSources(evidence, SID);
  (ctx.cards ||= []).push(evidence);
}

function showCreditDocument(data, ctx) {
  const card = el(`<div class="credit-document">
    <strong>Черновик кредитного заключения</strong>
    <button type="button" class="btn">Скачать Word</button><p class="kv" role="status"></p>
  </div>`);
  card.querySelector('button').onclick = async () => {
    const status = card.querySelector('[role=status]');
    const filename = 'Кредитное заключение.docx';
    try {
      const response = await fetch('/api/docx', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({markdown: data.markdown, filename}),
      });
      if (!response.ok) throw new Error('Не удалось сформировать Word.');
      saveBlob(await response.blob(), filename);
    } catch (error) { status.textContent = error.message; }
  };
  (ctx.cards ||= []).push(card);
}
