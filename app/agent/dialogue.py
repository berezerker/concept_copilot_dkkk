"""Состояние задачи, которое передаётся между ходами чата по книге."""
from uuid import uuid4

from ..workbook import cell_trace


def ask_user(session, args, emit):
    question = str(args.get("question") or "").strip()
    options = args.get("options", [])
    if not question or len(question) > 600 or not isinstance(options, list) or len(options) > 4:
        raise ValueError("Нужен один короткий вопрос и до четырёх вариантов")
    choices = []
    for item in options:
        label = str(item.get("label") or "").strip()
        detail = str(item.get("detail") or "").strip()
        refs = item.get("refs", [])
        if not label or len(label) > 140 or len(detail) > 240 or len(refs) > 4:
            raise ValueError("Коротко подпишите каждый вариант и укажите до четырёх исходных ячеек")
        refs = [cell_trace.ref_for(cell_trace.cell(session.idx, ref)) for ref in refs]
        choices.append({"label": label, "detail": detail, "refs": refs})
    prompt = {"id": uuid4().hex, "question": question, "options": choices}
    session.pending_clarification = prompt
    emit("clarification", prompt)
    return {"waiting_for_user": True}


def accept_reply(session, text, question_id=None, option=None):
    pending = getattr(session, "pending_clarification", None)
    if question_id is not None:
        if not pending or pending["id"] != question_id or option is None or not 0 <= option < len(pending["options"]):
            raise ValueError("Этот вопрос уже закрыт. Ответьте в диалоге.")
        choice = pending["options"][option]
        text = choice["label"]
        reply = {"question": pending["question"], "choice": choice}
    elif pending:
        reply = {"question": pending["question"], "reply": text}
    else:
        return text, False
    session.pending_clarification = None
    session.clarifications = [*getattr(session, "clarifications", [])[-3:], reply]
    return text, True


def task_context(session):
    context = {}
    if replies := getattr(session, "clarifications", []):
        context["clarifications"] = replies
    last = getattr(session, "active_scenario_id", None)
    run = getattr(session, "verified_scenarios", {}).get(last)
    if run:
        context["last_verified_scenario"] = {
            "plan_id": last,
            "inputs": [{k: cell.get(k) for k in (
                "source", "source_label", "source_period", "parameter_id", "operation", "requested_change",
                "percent_scale", "requested_pct", "before", "proposed",
            )} for cell in run["inputs"]],
            "outputs": [{k: cell.get(k) for k in ("target", "target_label", "period")} for cell in run["metrics"]],
        }
    return context


def read_dialogue_context(session, args, emit):
    context = task_context(session)
    if not context:
        raise ValueError("В диалоге пока нет подтверждённого выбора или проверенного сценария.")
    return context


ASK_USER_TOOL = {
    "name": "ask_user", "fn": ask_user,
    "description": "Приостановить задачу и задать один вопрос, когда нужен выбор пользователя. "
                   "Варианты показываются в чате, можно ответить и своей фразой.",
    "parameters": {"type": "object", "properties": {
        "question": {"type": "string"},
        "options": {"type": "array", "items": {"type": "object", "properties": {
            "label": {"type": "string"},
            "detail": {"type": "string"},
            "refs": {"type": "array", "description": "Найденные адреса A1, если уместно",
                     "items": {"type": "string"}},
        }, "required": ["label"]}},
    }, "required": ["question"]},
}

DIALOGUE_CONTEXT_TOOL = {
    "name": "read_dialogue_context", "fn": read_dialogue_context,
    "description": "Прочитать подтверждённый выбор пользователя и привязки последнего проверенного сценария "
                   "в этой книге. Используй, когда продолжаешь задачу после вопроса или меняешь сценарий.",
    "parameters": {"type": "object", "properties": {}},
}
