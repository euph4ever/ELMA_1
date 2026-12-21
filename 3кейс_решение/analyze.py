import csv
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
CUTOFF = datetime(2026, 9, 29)
DAY = timedelta(days=1)


def records(root, table):
    name = table + ".csv"
    with (root / "db_structure" / name).open(encoding="utf-8-sig") as schema:
        fields = schema.readline().strip().split(";")
    with (root / name).open(encoding="utf-8-sig", newline="") as stream:
        for values in csv.reader(stream, delimiter=";"):
            yield dict(zip(fields, values, strict=True))


def successful_orders(root, output):
    statuses = Counter()
    paid = {row["order_id"] for row in records(root, "transactions")
            if row["status"] == "completed"}
    users = defaultdict(list)
    for row in records(root, "orders"):
        statuses[row["status"]] += 1
        account = row["user_id"]
        stamp = datetime.fromisoformat(row["updated_at"])
        if stamp >= CUTOFF or Decimal(row["amount"]) <= 0:
            continue
        if row["status"] == "paid" and row["id"] in paid:
            result = "trial" if row["trial"] == "t" else "purchase"
        elif row["status"] == "failed" and row["trial"] == "f":
            result = "failure"
        else:
            continue
        users[account].append((stamp, row["id"], result, row["period_id"]))
    missing = set(users)
    for row in records(root, "users"):
        missing.discard(row["id"])
    if missing:
        raise ValueError("Есть заказы без аккаунта")
    with (output / "order_statuses.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Status", "Orders", "Share"])
        for status, amount in statuses.most_common():
            writer.writerow([status, amount, amount / statuses.total()])
    return users


def measure(histories, months):
    periods = Counter()
    repurchase = Counter()
    after_failure = Counter()
    after_trial = Counter()
    for history in histories.values():
        history.sort()
        regular = [item for item in history if item[2] == "purchase"]
        trial = next((item for item in history if item[2] == "trial"), None)
        failed = next((item for item in history if item[2] == "failure"), None)
        first = regular[0] if regular else None
        if first:
            period = months[first[3]]
            periods[period] += 1
            if period == 1 and first[0] + 45 * DAY <= CUTOFF:
                if len(regular) == 1 or regular[1][0] >= first[0] + 45 * DAY:
                    repurchase["Нет второй покупки за 45 дней"] += 1
                else:
                    days = (regular[1][0] - first[0]).days
                    label = "До 27 дней" if days < 27 else "27–34 дня" if days < 35 else "35–44 дня"
                    repurchase[label] += 1
        if trial and trial[0] + 30 * DAY <= CUTOFF and (not first or first[0] > trial[0]):
            if not first or first[0] >= trial[0] + 30 * DAY:
                after_trial["Нет покупки за 30 дней"] += 1
            elif first[0] < trial[0] + 7 * DAY:
                after_trial["До 7 дней"] += 1
            else:
                after_trial["От 7 до 30 дней"] += 1
        if failed and months[failed[3]] > 1 and failed[0] + 7 * DAY <= CUTOFF:
            if first and first[0] <= failed[0]:
                continue
            if not first or first[0] >= failed[0] + 7 * DAY:
                after_failure["Нет покупки за 7 дней"] += 1
            elif months[first[3]] == 1:
                after_failure["Купили на месяц"] += 1
            else:
                after_failure["Купили на более долгий срок"] += 1
    return {"Срок первой покупки, мес.": periods, "Вторая покупка": repurchase,
            "После неудачи с долгим сроком": after_failure, "После триала": after_trial}


def main(root, output):
    output.mkdir(exist_ok=True, parents=True)
    months = {row["id"]: int(row["duration_months"]) for row in records(root, "product_periods")}
    results = measure(successful_orders(root, output), months)
    with (output / "purchase_groups.csv").open("w", encoding="utf-8", newline="") as stream:
        output = csv.writer(stream)
        output.writerow(["Группа", "Исход", "Аккаунты", "Всего в группе", "Доля, %"])
        for group, outcomes in results.items():
            total = sum(outcomes.values())
            for label, amount in sorted(outcomes.items()):
                output.writerow([group, label, amount, total, round(100 * amount / total, 2)])


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--data", type=Path, default=HERE.parents[1] / "3кейс" / "data")
    cli.add_argument("--output", type=Path, default=HERE)
    args = cli.parse_args()
    main(args.data, args.output)
