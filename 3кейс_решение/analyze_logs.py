import csv
import hashlib
import io
import re
import argparse
import zipfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
MARKERS = {
    b"Received 401 error for ": "401",
    b"Request retry successful": "retry",
}
TIME = re.compile(rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?")


def read_messages(data):
    for marker, kind in MARKERS.items():
        offset = data.find(marker)
        while offset >= 0:
            start = data.rfind(b"\n", 0, offset) + 1
            stamp = TIME.search(data, start, offset)
            if stamp:
                yield datetime.fromisoformat(stamp[0].decode("ascii")), kind
            offset = data.find(marker, offset + len(marker))


def scan_archive(path):
    owners = defaultdict(set)
    extracted = {}
    files = 0
    with zipfile.ZipFile(path) as outer:
        incidents = [item for item in outer.infolist() if item.filename.lower().endswith(".zip")]
        for number, item in enumerate(incidents, 1):
            account = item.filename.split("/")[1]
            with zipfile.ZipFile(io.BytesIO(outer.read(item))) as bundle:
                for entry in bundle.infolist():
                    if not entry.filename.lower().endswith(".log"):
                        continue
                    files += 1
                    data = bundle.read(entry)
                    digest = hashlib.sha256(data).digest()
                    owners[digest].add(account)
                    if digest not in extracted:
                        extracted[digest] = list(read_messages(data))
            if number % 100 == 0:
                print(number, "из", len(incidents), flush=True)

    timeline = defaultdict(set)
    ambiguous = 0
    for digest, accounts in owners.items():
        if len(accounts) == 1:
            timeline[next(iter(accounts))].update(extracted[digest])
        else:
            ambiguous += 1
    print("Архивы, файлы, уникальные файлы, спорные файлы:",
          len(incidents), files, len(owners), ambiguous)
    return timeline


def episodes(events):
    times = sorted(stamp for stamp, kind in events if kind == "401")
    retries = sorted(stamp for stamp, kind in events if kind == "retry")
    cursor = 0
    for index, start in enumerate(times):
        if index and (start - times[index - 1]).total_seconds() <= 60:
            continue
        while cursor < len(retries) and retries[cursor] < start:
            cursor += 1
        delay = (retries[cursor] - start).total_seconds() if cursor < len(retries) else None
        if delay is None or delay > 60:
            yield "Нет отметки за 60 с"
        elif delay <= 5:
            yield "До 5 с включительно"
        else:
            yield "Свыше 5 до 60 с"


def main(root, output):
    output.mkdir(exist_ok=True, parents=True)
    timeline = scan_archive(root / "logs.zip")
    with (root / "users.csv").open(encoding="utf-8-sig", newline="") as stream:
        known = {row[0] for row in csv.reader(stream, delimiter=";") if row[0] in timeline}
    if known != set(timeline):
        raise ValueError("Для части папок не найден аккаунт в users")
    groups = defaultdict(list)
    for account, events in timeline.items():
        for label in episodes(events):
            groups[label].append(account)
    print("Аккаунты с логами, с 401, эпизоды:", len(timeline),
          len(set().union(*groups.values())), sum(map(len, groups.values())))
    with (output / "retries.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["До успешного повтора", "Эпизоды", "Аккаунты"])
        for label, accounts in sorted(groups.items()):
            writer.writerow([label, len(accounts), len(set(accounts))])


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--data", type=Path, default=HERE.parents[1] / "3кейс" / "data")
    cli.add_argument("--output", type=Path, default=HERE)
    args = cli.parse_args()
    main(args.data, args.output)
