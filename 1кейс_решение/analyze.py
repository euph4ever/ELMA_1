import csv
import argparse
import pandas as pd
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
LIMIT = datetime.fromisoformat("2026-07-01T00:00:00+03:00")
CHECK = "Проверка заявки"
MANAGER = "Согласование руководителем"
BUDGET = "Согласование бюджета"
LEGAL = "Проверка договора"
BUY = "Исполнение заявки"
FIX = "Доработка заявки"
AUDIT = "Внеплановая проверка"
ROLES = {CHECK: "specialist", MANAGER: "manager", BUDGET: "finance",
         LEGAL: "legal", BUY: "procurement", FIX: "requester", AUDIT: "auditor"}


def working_seconds(start, end):
    day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    seconds = 0
    while day < end:
        if day.weekday() < 5:
            left = max(start, day + timedelta(hours=9))
            right = min(end, day + timedelta(hours=18))
            seconds += max(0, (right - left).total_seconds())
        day += timedelta(days=1)
    return int(seconds)


def read_log(path):
    histories = defaultdict(list)
    excluded = []
    identifiers = set()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for event in csv.DictReader(stream):
            if event["EventId"] in identifiers:
                raise ValueError("Повтор EventId")
            identifiers.add(event["EventId"])
            event["time"] = datetime.fromisoformat(event["Timestamp"])
            if event["time"] > LIMIT:
                excluded.append({k: v for k, v in event.items() if k != "time"})
            else:
                histories[event["ProcessInstanceId"]].append(event)
    for events in histories.values():
        events.sort(key=lambda row: int(row["EventIndex"]))
        assert events[0]["EventType"] == "process_started"
        for index, row in enumerate(events, 1):
            assert int(row["EventIndex"]) == index
            for field in ("RequestType", "Amount", "TemplateVersion"):
                assert row[field] == events[0][field]
            if index > 1:
                assert events[index - 2]["time"] <= row["time"]
    return histories, excluded


def collect_tasks(histories):
    samples = defaultdict(list)
    tasks = defaultdict(list)
    seen = set()
    for pid, events in histories.items():
        pending = {}
        for event in events:
            key = event["TaskId"]
            if event["EventType"] == "task_created":
                assert key and key not in seen
                seen.add(key)
                pending[key] = event
            elif event["EventType"] == "task_completed":
                start = pending.pop(key)
                assert event["ActivityId"] == start["ActivityId"]
                work = working_seconds(start["time"], event["time"])
                group = (start["RequestType"], start["ActivityName"])
                samples[group].append(work)
                tasks[pid].append((start, event, work))
        for start in pending.values():
            tasks[pid].append((start, None, working_seconds(start["time"], LIMIT)))
    return tasks, samples


def check_route(events):
    finished = [event for event in events if event["EventType"] == "task_completed"]
    names = [event["ActivityName"] for event in finished]
    kind = events[0]["RequestType"]
    if events[-1]["Result"] == "fulfilled":
        sequence = [CHECK, MANAGER, BUDGET]
        if kind == "contract":
            sequence.append(LEGAL)
        sequence.append(BUY)
        for step in sequence:
            if step not in names:
                yield "Пропуск этапа", f"{kind}: заявка исполнена без закрытия «{step}». Последовательность: {' → '.join(names)}."
        if BUY in names:
            order = next(row for row in events if row["ActivityName"] == BUY and row["EventType"] == "task_created")
            for step in sequence[:-1]:
                if step in names:
                    last = next(row for row in reversed(finished) if row["ActivityName"] == step)
                    if int(order["EventIndex"]) < int(last["EventIndex"]):
                        yield "Раннее исполнение", (f"{kind}: задание закупщику создано на шаге {order['EventIndex']} "
                            f"({order['Timestamp']}), а «{step}» закрыто только на шаге "
                            f"{last['EventIndex']} ({last['Timestamp']}).")
    for row in finished:
        stage = row["ActivityName"]
        index = row["EventIndex"]
        if row["Role"] != ROLES[stage]:
            yield "Другая роль", (f"Шаг {index}, «{stage}»: решение {row['Result']} принял "
                                  f"{row['Role']}. Для этого этапа предусмотрена роль {ROLES[stage]}.")
        if stage == MANAGER and row["UserId"] == events[0]["UserId"] and row["Result"] == "accept":
            yield "Самосогласование", (f"У запуска и одобрения на шаге {index} один UserId "
                                      f"({row['UserId']}). Проверить полномочия инициатора.")
    for first, second in zip(finished, finished[1:]):
        if first["ActivityName"] == second["ActivityName"]:
            yield "Повтор этапа", (f"«{first['ActivityName']}» закрыто дважды подряд на шагах "
                f"{first['EventIndex']} и {second['EventIndex']}. TaskId различаются, между закрытиями нет доработки.")
    returns = [row["EventIndex"] for row in finished if row["Result"] == "return"]
    if len(returns) >= 3:
        yield "Серия доработок", (f"Возвратов: {len(returns)} (шаги {', '.join(returns)}), "
            f"повторных проверок: {names.count(CHECK) - 1}. Обычно возвратов не больше одного. Уточнить причины.")
    checks = [row["EventIndex"] for row in finished if row["ActivityName"] == AUDIT]
    if checks:
        yield "Дополнительный контроль", (f"Действия auditor на шагах {', '.join(checks)}. "
            f"Между ними — согласование бюджета. Уточнить основание обеих проверок.")


def check_time(tasks, samples, factor=5):
    for start, end, work in tasks:
        kind, step = start["RequestType"], start["ActivityName"]
        group = samples[kind, step]
        if len(group) < 20:
            continue
        typical = median(group)
        calendar = int(((end["time"] if end else LIMIT) - start["time"]).total_seconds())
        label = f"{kind}, «{step}», создание на шаге {start['EventIndex']}"
        if work > factor * typical:
            status = "Долгое ожидание на срезе" if end is None else "Долгое выполнение"
            bound = "к срезу уже" if end is None else "прошло"
            yield status, (f"{label}: {bound} {work / 3600:.3f} рабочего часа "
                f"({calendar / 3600:.3f} календарного). Медиана {typical / 3600:.3f} ч, превышение в {work / typical:.1f} раза.")
        elif end and max(calendar, work) * factor < typical:
            yield "Быстрое закрытие", (f"{label}: закрытие на шаге {end['EventIndex']} через "
                f"{calendar} с, из них {work} рабочих. Медиана группы {typical:g} рабочих секунд.")


def export_statistics(folder, histories, tasks, excluded):
    routes = []
    times = []
    for pid, events in histories.items():
        path = " > ".join(e["ActivityName"] for e in events if e["EventType"].endswith("_completed"))
        routes.append((events[0]["RequestType"], events[-1]["EventType"] == "process_completed", path))
        for start, end, work in tasks[pid]:
            if end:
                hours = (end["time"] - start["time"]).total_seconds() / 3600
                times.append((start["RequestType"], start["ActivityName"], work / 3600, hours))

    routes = pd.DataFrame(routes, columns=["RequestType", "Completed", "Route"])
    counts = routes.value_counts().reset_index(name="NumberOfCases")
    counts["ShareWithinType"] = counts.NumberOfCases / counts.groupby("RequestType").NumberOfCases.transform("sum")
    counts.to_csv(folder / "route_statistics.csv", index=False)

    times = pd.DataFrame(times, columns=["RequestType", "ActivityName", "Work", "Calendar"])
    stats = times.groupby(["RequestType", "ActivityName"]).agg(
        CompletedTasks=("Work", "size"), MedianWorkHours=("Work", "median"), MedianCalendarHours=("Calendar", "median"))
    base = stats.MedianWorkHours.where(stats.CompletedTasks >= 20)
    stats["LowerWorkHours"] = base / 5
    stats["UpperWorkHours"] = base * 5
    stats.to_csv(folder / "duration_statistics.csv")
    pd.DataFrame(excluded).to_csv(folder / "events_after_cutoff.csv", index=False)


def main(path, folder):
    histories, excluded = read_log(path)
    tasks, samples = collect_tasks(histories)
    findings = []
    results = Counter()
    returns = Counter()
    roles = Counter()
    for pid, events in histories.items():
        results[events[-1]["Result"] if events[-1]["EventType"] == "process_completed" else "open"] += 1
        returns[sum(row["Result"] == "return" for row in events)] += 1
        roles.update((row["ActivityName"], row["Role"]) for row in events if row["EventType"] == "task_completed")
        for rule in (check_route(events), check_time(tasks[pid], samples)):
            findings.extend((pid, category, detail) for category, detail in rule)
    assert len(findings) == len(set(findings))
    folder.mkdir(exist_ok=True, parents=True)
    table = pd.DataFrame(sorted(findings), columns=["ProcessInstanceId", "AnomalyType", "Explanation"])
    table.to_csv(folder / "anomalies.csv", index=False)
    export_statistics(folder, histories, tasks, excluded)
    print(results, returns, roles, sep="\n")
    print("После среза:", len(excluded), "Строк и заявок:", len(table), table.ProcessInstanceId.nunique())
    print(table.groupby("AnomalyType").ProcessInstanceId.agg(["size", "nunique"]))
    for factor in (4, 5, 10):
        ids = {(pid, issue, detail) for pid in histories for issue, detail in check_time(tasks[pid], samples, factor)}
        print(factor, Counter(issue for _, issue, _ in ids))
        if factor == 4:
            first = ids
        print("Различий с коэффициентом 4:", len(first ^ ids))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--input", type=Path, default=HERE.parents[1] / "1кейс" / "students.csv")
    cli.add_argument("--output", type=Path, default=HERE)
    args = cli.parse_args()
    main(args.input, args.output)
