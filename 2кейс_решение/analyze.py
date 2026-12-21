import argparse
import json
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
PID = "ProcessInstanceId"


def load_events(path):
    events = pd.read_csv(path, encoding="utf-8-sig", dtype={"EventIndex": int})
    events = events.sort_values([PID, "EventIndex"]).reset_index(drop=True)
    events["Timestamp"] = pd.to_datetime(events["Timestamp"])
    by_case = events.groupby(PID)
    assert events.EventId.is_unique
    assert (events.EventIndex == by_case.cumcount() + 1).all()
    assert by_case.Timestamp.diff().dropna().ge(pd.Timedelta(0)).all()
    assert events.TemplateVersion.nunique() == 1
    assert by_case.Amount.nunique().eq(1).all()
    assert events.EventType.eq("process_started").equals(by_case.cumcount().eq(0))
    assert events.EventType.eq("process_completed").equals(by_case.cumcount(ascending=False).eq(0))
    closed = events.loc[events.EventType == "task_completed", "TaskId"]
    assert closed.notna().all() and closed.is_unique
    names = events[["ActivityId", "ActivityName"]].drop_duplicates()
    assert names.ActivityId.is_unique and names.ActivityName.is_unique
    return events


def make_routes(events):
    by_case = events.groupby(PID)
    cases = by_case.agg(Route=("ActivityName", " > ".join), Outcome=("Result", "last"),
                        Amount=("Amount", "first"))
    cases["Rework"] = events.Result.eq("return").groupby(events[PID]).sum()
    cases["Extra"] = events.ActivityName.eq("Дополнительное согласование").groupby(events[PID]).any()
    counts = cases.groupby("Route").size().reset_index(name="NumberOfCases")
    counts = counts.sort_values(["NumberOfCases", "Route"], ascending=[False, True], ignore_index=True)
    counts.insert(0, "Variant", [f"V{i + 1:02d}" for i in counts.index])
    counts["Share"] = counts.NumberOfCases / len(cases)
    assert counts.NumberOfCases.sum() == len(cases)
    assert abs(counts.Share.sum() - 1) < 1e-10
    return cases, counts


def count_edges(events):
    pairs = events[[PID, "ActivityName"]].rename(columns={"ActivityName": "SourceActivity"})
    pairs["TargetActivity"] = events.groupby(PID).ActivityName.shift(-1)
    pairs = pairs.dropna(subset=["TargetActivity"])
    result = pairs.groupby(["SourceActivity", "TargetActivity"]).agg(
        EventPairs=(PID, "size"), NumberOfCases=(PID, "nunique")).reset_index()
    assert result.EventPairs.sum() == len(events) - events[PID].nunique()
    return result


def main(source, output):
    events = load_events(source)
    cases, variants = make_routes(events)
    edges = count_edges(events)
    successful = cases[cases.Outcome == "fulfilled"]
    summary = {
        "events": len(events),
        "cases": len(cases),
        "activities": events.ActivityName.nunique(),
        "outcomes": cases.Outcome.value_counts().to_dict(),
        "rework": cases.Rework.value_counts().to_dict(),
        "additional_approval": int(successful.Extra.sum()),
        "largest_without_approval": float(successful.loc[~successful.Extra, "Amount"].max()),
        "smallest_with_approval": float(successful.loc[successful.Extra, "Amount"].min()),
        "exceptions_to_150000": int((successful.Extra != successful.Amount.gt(150000)).sum()),
        "pairs": int(edges.EventPairs.sum()),
        "transitions": len(edges),
        "routes": len(variants)
    }
    output.mkdir(parents=True, exist_ok=True)
    edges.to_csv(output / "transition_frequencies.csv", index=False)
    edges[["SourceActivity", "TargetActivity"]].to_csv(output / "student_transitions.csv", index=False)
    variants.to_csv(output / "variants.csv", index=False)
    report = json.dumps(summary, indent=2, ensure_ascii=False)
    (output / "analysis_summary.json").write_text(report, encoding="utf-8")
    print(report)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--input", type=Path, default=HERE.parents[1] / "2кейс" / "students.csv")
    cli.add_argument("--output", type=Path, default=HERE)
    args = cli.parse_args()
    main(args.input, args.output)
