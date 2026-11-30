"""Отраслевые и кредитные проверки для свободного запроса агента."""
from ..workbook import credit_review


def get_credit_review(s, args, emit):
    data = credit_review.inspect(s)
    metric_id = args.get("metric")
    if metric_id:
        metric = next((item for item in data["covenants"] if item["id"] == metric_id), None)
        if metric is None:
            raise ValueError("Показатель отсутствует в справочнике этой книги")
        periods = set(args.get("periods", []))
        return {**metric, "bindings": [
            {**item, "preview": [cell for cell in item["preview"] if not periods or cell["period"] in periods][:6]}
            for item in metric["bindings"]
        ]}
    key = args.get("check_id")
    if key:
        check = next((check for check in data["checks"] if check["id"] == key), None)
        if check is None:
            raise ValueError("Проверка отсутствует в выбранных профилях книги")
        return {"version": data["version"], "check": check}
    order = {"inactive_only": 0, "review": 1, "source_detail_unavailable": 2, "limited": 3,
             "confirm_applicability": 4, "found": 5, "mapped": 6, "not_applicable": 7}
    checks = sorted(data["checks"], key=lambda item: order[item["status"]])
    return {"version": data["version"], "model": data["model"], "baseline": data["baseline"],
            "profiles": [profile for profile in data["profiles"] if profile["included"]],
            "checks": [{"id": check["id"], "title": check["title"], "status": check["status"],
                        "source": check["source"]} for check in checks],
            "confirmed_covenant": data["confirmed_covenant"],
            "reconciliations": [{"id": item["id"], "name": item["name"], "periods": list(item["periods"])}
                                for item in data["reconciliations"]]}


def confirm_dialogue_covenant(s, args, emit):
    sheet, row, _ = credit_review.cells.cell(s.idx, args["ref"])
    rule = {key: args[key] for key in ("metric", "op", "threshold", "source", "periods")}
    return credit_review.confirm_covenant(s, {**rule, "sheet": sheet, "row": row})


def draft_credit_conclusion(s, args, emit):
    plan_id = args.get("plan_id") or getattr(s, "active_scenario_id", None)
    draft = credit_review.conclusion(s, plan_id)
    emit("credit_document", {"plan_id": plan_id, "markdown": draft["markdown"]})
    return {"plan_id": plan_id, "covenant": draft["covenant"], "document_ready": True}


TOOLS_REVIEW = [
    {"name": "get_credit_review", "fn": get_credit_review,
     "description": "Показать применённые профили модели, отраслевые проверки и отмеченные пробелы. "
                    "По check_id вернуть признаки, ячейки, источники и уже измеренные эффекты. Пересчёта нет.",
     "parameters": {"type": "object", "properties": {
         "check_id": {"type": "string"}, "metric": {"type": "string"},
         "periods": {"type": "array", "items": {"type": "string"}},
     }}},
    {"name": "confirm_dialogue_covenant", "fn": confirm_dialogue_covenant,
     "description": "Сохранить подтверждённые пользователем условия из договора. Привязка, порог, источник "
                    "и периоды должны быть явно заданы пользователем. Для пробного порога не вызывать.",
     "parameters": {"type": "object", "properties": {
         "metric": {"type": "string"}, "ref": {"type": "string", "description": "Адрес A1 из выбранной строки"},
         "op": {"type": "string", "enum": [">=", "<="]}, "threshold": {"type": "number"},
         "source": {"type": "string"}, "periods": {"type": "array", "items": {"type": "string"}},
     }, "required": ["metric", "ref", "op", "threshold", "source", "periods"]}},
    {"name": "draft_credit_conclusion", "fn": draft_credit_conclusion,
     "description": "Подготовить скачиваемый черновик по подтверждённому расчёту по запросу аналитика. "
                    "По умолчанию использует последний завершённый агентом расчёт, plan_id выбирает другой.",
     "parameters": {"type": "object", "properties": {"plan_id": {"type": "string"}}}},
    {"name": "get_confirmed_covenant_result",
     "fn": lambda s, args, emit: credit_review.covenant_result(s, args.get("plan_id")),
     "description": "Проверить подтверждённый пользователем ковенант по живой базе Excel или проверенному "
                    "сценарию plan_id. Сверяет точные ячейки и охват всех выбранных периодов.",
     "parameters": {"type": "object", "properties": {"plan_id": {"type": "string"}}}},
    {"name": "reconcile_credit_metric", "fn": lambda s, args, emit: credit_review.reconcile(s, args),
     "description": "Сверить строку EBITDA с EBIT и амортизацией либо DSCR с CFADS и обслуживанием долга. "
                    "Сопоставимость, определение и знак третьей статьи должны быть подтверждены.",
     "parameters": {"type": "object", "properties": {
         "definition": {"type": "string", "enum": ["ebitda", "dscr"]},
         "period": {"type": "string"},
         "refs": {"type": "array", "items": {"type": "string"},
                  "description": "Три адреса A1: проверяемый показатель, первый и второй компоненты"},
         "sign": {"type": "integer", "enum": [-1, 1]},
         "tolerance": {"type": "number"},
         "source": {"type": "string", "description": "Основание выбранного определения"},
         "comparable_basis": {"type": "boolean", "description": "Подтверждены валюта, масштаб и периметр"},
     }, "required": ["definition", "period", "refs", "sign", "tolerance", "source", "comparable_basis"]}},
]
