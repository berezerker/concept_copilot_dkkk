"""Разрешение целей, подготовка и выполнение проверяемого Excel-сценария."""
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

from ..workbook import cell_trace as cells
from ..workbook.transaction import same_values, validate_overrides
from .tools_probe import (INPUT_CHANGE_PROPERTIES, _target, apply_input_change, describe_target,
                          input_effect, require_excel, resolve_input_selector)


LIMIT = 8


def _baseline(s, refs):
    values = s.engine.read(refs)
    if len(values) != len(refs) or any(len(b) != 1 or len(b[0]) != 1 or
                                       not cells.numeric(b[0][0]) for b in values):
        raise ValueError("Для всех входов и результатов нужны конечные числовые значения Excel")
    return dict(zip(refs, values))


def prepare_excel_scenario(s, args, emit):
    """Разрешает весь сценарий и возвращает проверенный план. Записей в книгу нет."""
    shocks, metrics = args.get("shocks"), args.get("metrics")
    if not all(isinstance(items, list) and 1 <= len(items) <= LIMIT and
               all(isinstance(item, dict) for item in items) for items in (shocks, metrics)):
        raise ValueError(f"Нужно от 1 до {LIMIT} входов и столько же контрольных ячеек")
    require_excel(s)
    resolved = []
    for i, item in enumerate(metrics, start=1):
        try:
            resolved.append(_target(s, item))
        except (KeyError, ValueError) as e:
            raise ValueError(f"Результат {i} (metrics) — {e}") from e
    inputs = [resolve_input_selector(s, shock) for shock in shocks]
    outputs = [describe_target(s, *item) for item in resolved]
    source_refs = [detail["source"] for _, detail in inputs]
    target_refs = [detail["target"] for detail in outputs]
    refs = source_refs + target_refs
    if len(set(refs)) != len(refs):
        raise ValueError("Адреса входов и результатов должны быть уникальны и не пересекаться")
    reason = str(args.get("experiment_reason") or "").strip()
    baseline = _baseline(s, refs)
    overrides, changes = [], []
    for node, detail in inputs:
        ref = detail["source"]
        before = baseline[ref][0][0]
        proposed = apply_input_change(before, detail)
        paths = [{"target": out["target"], **cells.trace(s.idx, target, node)}
                 for (target, _), out in zip(resolved, outputs)]
        if not reason and not any(path["status"] == "found" for path in paths):
            raise ValueError(f"{ref}: путь до выбранных результатов не найден. Для пробного пересчёта укажите его цель.")
        changes.append({**detail, "before": before, "proposed": proposed, "paths": paths})
        overrides.append({"ref": ref, "values": [[proposed]], "expected_input": baseline[ref]})
    validate_overrides(overrides)
    plan = {"plan_id": uuid4().hex, "file_hash": s.idx.file_hash, "phase": "preflight",
            "inputs": changes, "metrics": [{**out, "before": baseline[out["target"]][0][0]} for out in outputs],
            "experiment_reason": reason or None}
    plans = s.scenario_plans
    if len(plans) >= LIMIT:
        del plans[next(iter(plans))]
    plans[plan["plan_id"]] = (deepcopy(plan), deepcopy(metrics), deepcopy(shocks), refs, baseline, overrides)
    emit("progress", {"text": "Предпроверка Excel завершена. Адреса и исходные значения зафиксированы."})
    return plan


def execute_excel_scenario(s, args, emit):
    """Выполняет точные изменения из плана. Каждый расчёт завершается проверкой общей базы."""
    require_excel(s)
    saved = s.scenario_plans.get(args.get("plan_id"))
    if not saved:
        raise ValueError("План сценария отсутствует или устарел. Подготовьте его заново.")
    plan, metric_selectors, input_selectors, refs, baseline, overrides = saved
    if plan["file_hash"] != s.idx.file_hash:
        raise ValueError("Книга изменилась. Подготовьте сценарий заново.")
    current_targets = [cells.ref_for(_target(s, item)[0]) for item in metric_selectors]
    current_sources = [resolve_input_selector(s, item)[1]["source"] for item in input_selectors]
    if (current_targets != [m["target"] for m in plan["metrics"]]
            or current_sources != [item["source"] for item in plan["inputs"]]):
        raise ValueError("Книга или привязка изменились. Подготовьте сценарий заново.")

    def recalc(changes):
        values, iterations = s.engine.scenario(changes, refs, refs, expected_watch=baseline)
        transaction = s.engine.transactions[-1]
        if transaction["status"] != "verified" or not transaction.get("restored"):
            raise RuntimeError("Восстановление сценария не подтверждено")
        actual = dict(zip(refs, values))
        applied = {ch["ref"]: ch["values"] for ch in changes}
        if any(not same_values(actual[ref], applied.get(ref, baseline[ref]), tol=0)
               for ref in refs[:len(overrides)]):
            raise RuntimeError("Фактические изменения входов отличаются от проверенного плана")
        return {
            "inputs": [{"ref": item["source"], "after": actual[item["source"]][0][0],
                        **input_effect(item["before"], actual[item["source"]][0][0], item)}
                       for item in plan["inputs"] if item["source"] in applied],
            "metrics": [{"ref": m["target"], "after": actual[m["target"]][0][0],
                         "delta": actual[m["target"]][0][0] - m["before"]} for m in plan["metrics"]],
            "transaction": transaction, "iterations": iterations,
        }

    individual = []
    if args.get("compare_individual") and len(overrides) > 1:
        for change in overrides:
            emit("progress", {"text": f"Отдельный пересчёт Excel: {change['ref']}"})
            individual.append(recalc([change]))
    emit("progress", {"text": "Совместный пересчёт Excel и проверка отката…"})
    result = recalc(overrides)
    restored = _baseline(s, refs)
    if any(not same_values(restored[ref], baseline[ref], tol=0 if ref in refs[:len(overrides)] else 1e-6)
           for ref in refs):
        raise RuntimeError("База после завершения серии отличается от плана")
    s.scenario_plans.pop(plan["plan_id"], None)
    separate_trials = individual or ([result] if len(overrides) == 1 else [])
    zero_effect = [trial["inputs"][0]["ref"] for trial in separate_trials
                   if all(metric["delta"] == 0 for metric in trial["metrics"])]
    verified = {"plan_id": plan["plan_id"], "file_hash": plan["file_hash"], "phase": "verified",
                "verified_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "rollback_verified": True}
    if zero_effect:
        verified.update(zero_effect_inputs=zero_effect,
                        note="Эти отдельные шоки не изменили выбранные результаты в Excel. "
                             "При неоднозначной привязке проверь другие подходящие входы.")
    verified.update(
        combined=result,
        individual=individual,
        inputs=[{k: v for k, v in item.items() if k != "paths"} for item in plan["inputs"]],
        metrics=[{k: v for k, v in item.items() if k != "target_formula"} for item in plan["metrics"]],
    )
    verified["formula_paths"] = [
        {"source": item["source"], "target": match["target"], "cells": match["path"]}
        for item in plan["inputs"] for match in item["paths"] if match["status"] == "found"
    ]
    history = s.verified_scenarios
    if len(history) >= 20:
        del history[next(iter(history))]
    history[plan["plan_id"]] = deepcopy(verified)
    return verified


def get_verified_excel_scenario(s, args, emit):
    """История подтверждённых результатов. Наличие записи не подтверждает живую базу."""
    plan_id = args.get("plan_id")
    history = s.verified_scenarios
    if plan_id:
        result = history.get(plan_id)
        if not result:
            raise ValueError("Сценарий не найден в истории текущей загрузки")
        return {**deepcopy(result), "historical": True, "recalculated": False}
    return {"historical": True, "scenarios": [
        {"plan_id": key, "verified_at": item["verified_at"],
         "inputs": [v["source"] for v in item["inputs"]],
         "metrics": [v["target"] for v in item["metrics"]]}
        for key, item in reversed(history.items())
    ]}


def revise_excel_scenario(s, args, emit):
    """Сохраняет привязки выбранного сценария и готовит новый план с указанными изменениями."""
    plan_id = args.get("plan_id") or getattr(s, "active_scenario_id", None)
    run = s.verified_scenarios.get(plan_id)
    if not run or not run["rollback_verified"]:
        raise ValueError("Уточните, какой проверенный сценарий нужно продолжить.")
    changes = args.get("changes", [])
    by_ref = {item["source"]: item for item in changes}
    if len(by_ref) != len(changes) or not by_ref.keys() <= {item["source"] for item in run["inputs"]}:
        raise ValueError("Укажите разные входы из выбранного сценария.")
    shocks = []
    for item in run["inputs"]:
        ref = item["source"]
        change = by_ref.get(ref, {})
        op = change.get("op", item["operation"])
        old_value = item.get("requested_pct") if item["operation"] == "pct" else item.get("requested_change")
        value = change.get("value", old_value if op == item["operation"] else None)
        periods = change.get("source_periods")
        selectors = [{"source": ref}]
        if periods:
            sheet, row, _ = cells.cell(s.idx, ref)
            row_ref = f"{cells.quote_sheetname(sheet)}!{row}"
            selectors = [{"source": row_ref, "source_period": period} for period in periods]
        for selector in selectors:
            shock = {**selector, "op": op, "value": value}
            if op == "pp":
                shock["percent_scale"] = change.get("percent_scale", item.get("percent_scale"))
            shocks.append(shock)
    metrics = [{"target": item["target"]} for item in run["metrics"]]
    if periods := args.get("output_periods"):
        rows = dict.fromkeys(cells.cell(s.idx, item["target"])[:2] for item in run["metrics"])
        metrics = [{"target": f"{cells.quote_sheetname(sheet)}!{row}", "period": period}
                   for sheet, row in rows for period in periods]
    return prepare_excel_scenario(s, {"shocks": shocks, "metrics": metrics,
                                      "experiment_reason": args.get("experiment_reason")}, emit)


def format_verified_excel_scenario(result):
    """Отчёт для пользователя из измеренных значений и подтверждённого отката."""
    def label(text, fallback):
        return " ".join(str(text or fallback).split()).replace("|", "¦")

    inputs = {item["source"]: item for item in result["inputs"]}
    metrics = {item["target"]: item for item in result["metrics"]}
    lines = [
        "### Результаты Excel",
        "",
        "| Показатель | Период | База | После совместного шока | Изменение |",
        "| --- | --- | ---: | ---: | ---: |",
    ]
    for observed in result["combined"]["metrics"]:
        metric = metrics[observed["ref"]]
        name = label(metric["target_label"], observed["ref"])
        period = metric["period"] or "—"
        unit = label(metric["target_unit"], "")
        if unit:
            name = f"{name} ({unit})"
        lines.append(f"| {name} | {period} | {metric['before']:.10g} | "
                     f"{observed['after']:.10g} | {observed['delta']:+.10g} |")

    lines += ["", "| Допущение | Период | База | После шока | Фактический шок |", "| --- | --- | ---: | ---: | ---: |"]
    for observed in result["combined"]["inputs"]:
        item = inputs[observed["ref"]]
        name = label(item["source_label"], observed["ref"])
        if item.get("operation") == "pp":
            shock = f"{observed['achieved_pp']:+.10g} п.п."
        elif item.get("operation") == "set":
            shock = f"{observed['achieved_delta']:+.10g} в единицах входа"
        else:
            shock = f"{observed['achieved_pct']:+.10g}%"
        lines.append(f"| {name} | {item['source_period'] or '—'} | {item['before']:.10g} | "
                     f"{observed['after']:.10g} | {shock} |")
    if result["individual"]:
        lines += ["", "| Допущение | Период входа | Показатель | Период результата | Изменение от отдельного шока |",
                  "| --- | --- | --- | --- | ---: |"]
        for trial in result["individual"]:
            ref = trial["inputs"][0]["ref"]
            item = inputs[ref]
            for observed in trial["metrics"]:
                metric = metrics[observed["ref"]]
                lines.append(f"| {label(item['source_label'], ref)} | {item['source_period'] or '—'} | "
                             f"{label(metric['target_label'], observed['ref'])} | {metric['period'] or '—'} | "
                             f"{observed['delta']:+.10g} |")
    refs = ", ".join(f"`{ref}`" if "`" not in ref else ref for ref in [*inputs, *metrics])
    lines += ["", "Откат Excel подтверждён.", "", f"Где в модели: {refs}."]
    return "\n".join(lines)


TOOLS_SCENARIO = [
    {"name": "prepare_excel_scenario", "fn": prepare_excel_scenario,
     "description": "Подготовить совместный шок до 8 входов. Принимает ячейки либо параметры из паспорта с периодами. "
                    "Возвращает plan_id, точные адреса, базу и пути формул. Книга не меняется.",
     "parameters": {"type": "object", "properties": {
         "shocks": {"type": "array", "items": {"type": "object", "properties": {
             "source": {"type": "string", "description": "Адрес лист!A1 либо строка лист!номер с source_period"},
             "parameter": {"type": "string", "description": "ID или имя параметра паспорта вместо source"},
             "source_period": {"type": "string", "description": "Точный период входа, обязателен с parameter"},
             **INPUT_CHANGE_PROPERTIES,
         }, "anyOf": [{"required": ["pct"]}, {"required": ["op", "value"]}]}},
         "metrics": {"type": "array", "description": "По одному объекту на каждый результат и период. "
                                                     'Например, {"metric":"metric:dscr","period":"2026"} '
                                                     'или {"target":"Лист!34","period":"2026"}.',
                     "items": {"type": "object", "properties": {
             "target": {"type": "string", "description": "Адрес лист!A1 либо строка лист!номер с period"},
             "metric": {"type": "string", "description": "ID показателя паспорта"},
             "concept": {"type": "string", "description": "Совместимый псевдоним для metric"},
             "period": {"type": "string", "description": "Точный период результата, например 2026"},
         }, "anyOf": [{"required": ["target"]}, {"required": ["metric", "period"]},
                      {"required": ["concept", "period"]}]}},
         "experiment_reason": {"type": "string", "description": "Цель пробного пересчёта, если карта не показывает путь"},
     }, "required": ["shocks", "metrics"]}},
    {"name": "execute_excel_scenario", "fn": execute_excel_scenario,
     "description": "Выполнить проверенный план из prepare_excel_scenario и вернуть измеренный эффект. "
                    "Входы и база сверяются до записи, результат выдаётся после подтверждения отката.",
     "parameters": {"type": "object", "properties": {
         "plan_id": {"type": "string"},
         "compare_individual": {"type": "boolean", "description": "Сначала измерить эффект каждого входа отдельно"},
     }, "required": ["plan_id"]}},
    {"name": "revise_excel_scenario", "fn": revise_excel_scenario,
     "description": "Переподготовить проверенный сценарий на живой базе по уточнению пользователя. "
                    "Сохраняет привязки и параметры, которых уточнение не касалось. Для запуска передай новый "
                    "plan_id в execute_excel_scenario.",
     "parameters": {"type": "object", "properties": {
         "plan_id": {"type": "string", "description": "По умолчанию последний сценарий текущей задачи"},
         "changes": {"type": "array", "items": {"type": "object", "properties": {
             "source": {"type": "string", "description": "Точный адрес входа из проверенного сценария"},
             "source_periods": {"type": "array", "items": {"type": "string"},
                                "description": "Заменить ячейку на периоды той же строки"},
             "op": INPUT_CHANGE_PROPERTIES["op"], "value": INPUT_CHANGE_PROPERTIES["value"],
             "percent_scale": INPUT_CHANGE_PROPERTIES["percent_scale"],
         }, "required": ["source"]}},
         "output_periods": {"type": "array", "items": {"type": "string"}},
         "experiment_reason": {"type": "string"},
     }}},
    {"name": "get_verified_excel_scenario", "fn": get_verified_excel_scenario,
     "description": "Найти подтверждённые результаты текущей загрузки без нового пересчёта. С plan_id читает "
                    "конкретный результат и измеренные эффекты. Это исторический снимок, он не подтверждает текущую базу.",
     "parameters": {"type": "object", "properties": {"plan_id": {"type": "string"}}}},
]
