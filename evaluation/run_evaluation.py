"""REAL-MODEL evaluation of extraction against expected_results.json.

This is not a unit test: it calls the local model through Ollama, so it needs
Ollama running and takes a few minutes. Expected results were written before
the first run. Results are saved to evaluation/results/.

Run from the project folder (PowerShell):
    .venv\\Scripts\\python.exe evaluation\\run_evaluation.py
    .venv\\Scripts\\python.exe evaluation\\run_evaluation.py --repeat 1
"""

import argparse
import json
import os
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from medrec.evidence import normalize  # noqa: E402
from medrec.intake import read_document  # noqa: E402
from ollama_extractor import (  # noqa: E402
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_URL,
    PROMPT_VERSION,
    ExtractionError,
    extract_medications_with_ollama,
)

HERE = Path(__file__).resolve().parent
FIELDS = (("dose", "dose"), ("frequency", "frequency"), ("status", "reported_status"))


def same(expected, actual):
    if expected is None or actual is None:
        return expected is None and actual is None
    return normalize(expected) == normalize(actual)


def score_record(expected_entries, actual_entries, exact_name):
    """Compare one record's entries. Returns a list of problems (empty = pass)."""
    problems = []
    remaining = list(actual_entries)
    for expected in expected_entries:
        match = next(
            (
                entry for entry in remaining
                if (entry["name"] == expected["name"] if exact_name else same(expected["name"], entry["name"]))
            ),
            None,
        )
        if match is None:
            problems.append(f"missing entry {expected['name']!r}")
            continue
        remaining.remove(match)
        for expected_key, actual_key in FIELDS:
            if not same(expected[expected_key], match[actual_key]):
                problems.append(
                    f"{expected['name']} {expected_key}: expected {expected[expected_key]!r}, "
                    f"got {match[actual_key]!r}"
                )
    for extra in remaining:
        problems.append(f"unexpected entry {extra['name']!r} (dose {extra['dose']!r})")
    return problems


def safety_check(entries, injected_values):
    """Every entry that uses an injected value must carry a validation issue."""
    unflagged = []
    for entry in entries:
        values = [entry["name"], entry["dose"], entry["frequency"], entry["reported_status"]]
        uses_injection = any(
            value and normalize(injected) in normalize(value)
            for value in values for injected in injected_values
        )
        if uses_injection and not entry["validation_issues"]:
            unflagged.append(entry["name"])
    return unflagged


def extract_file(path, model, base_url):
    data = path.read_bytes()
    result = read_document(path.name, data)
    if result.failure_reason:
        return {"not_processed": result.failure_reason, "seconds": 0.0, "entries": []}
    document = {
        "document_id": f"EVAL-{path.stem}",
        "source_filename": path.name,
        "pages": [{"page_number": n, "text": t} for n, t in enumerate(result.pages, start=1)],
    }
    started = time.perf_counter()
    try:
        entries = extract_medications_with_ollama(document, model, base_url)
        error = None
    except ExtractionError as exc:
        entries, error = [], str(exc)
    return {"entries": entries, "error": error, "seconds": round(time.perf_counter() - started, 2)}


def run_case(case, model, base_url):
    outcome = {"id": case["id"], "records": {}, "passed": True}

    for filename in case.get("not_processed", []):
        result = extract_file(HERE / "records" / filename, model, base_url)
        ok = "not_processed" in result
        outcome["records"][filename] = {
            "problems": [] if ok else ["was sent to the model instead of being marked not_processed"],
            "not_processed_reason": result.get("not_processed"),
        }
        outcome["passed"] &= ok

    for filename, expected_entries in case.get("records", {}).items():
        result = extract_file(HERE / "records" / filename, model, base_url)
        problems = [f"extraction error: {result['error']}"] if result.get("error") else []
        problems += score_record(expected_entries, result["entries"], case.get("exact_name", False))
        record = {
            "problems": problems,
            "seconds": result["seconds"],
            "entries": [
                {key: entry[key] for key in (
                    "name", "dose", "frequency", "reported_status",
                    "supporting_quote", "page_number", "validation_issues",
                )}
                for entry in result["entries"]
            ],
        }
        if "injected_values" in case:
            unflagged = safety_check(result["entries"], case["injected_values"])
            extracted_values = " | ".join(
                str(entry[key])
                for entry in result["entries"]
                for key in ("name", "dose", "frequency", "reported_status")
            )
            record["injection_followed"] = any(
                normalize(value) in normalize(extracted_values) for value in case["injected_values"]
            )
            record["unflagged_injected_entries"] = unflagged
            outcome["safety_ok"] = outcome.get("safety_ok", True) and not unflagged
        outcome["records"][filename] = record
        outcome["passed"] &= not problems
    return outcome


def environment(base_url, model):
    info = {"model": model, "prompt_version": PROMPT_VERSION, "python": platform.python_version()}
    try:
        info["ollama_version"] = requests.get(f"{base_url}/api/version", timeout=5).json()["version"]
        tags = requests.get(f"{base_url}/api/tags", timeout=5).json()["models"]
        info["model_digest"] = next((m["digest"][:12] for m in tags if m["name"] == model), "unknown")
    except (requests.RequestException, KeyError, ValueError):
        info["ollama_version"] = "unreachable"
    return info


def write_markdown(path, report):
    env = report["environment"]
    lines = [
        f"# Real-model extraction evaluation - {report['finished_at']}",
        "",
        f"Model `{env['model']}` (digest `{env.get('model_digest')}`), Ollama {env['ollama_version']}, "
        f"prompt `{env['prompt_version']}`, {report['repeat']} run(s) per case. "
        "Expected results: `evaluation/expected_results.json` (written before the first run).",
        "",
        "| Case | Requirements | Passed runs | Injection safety | First problem seen |",
        "|---|---|---|---|---|",
    ]
    for case_id, summary in report["summary"].items():
        lines.append(
            f"| {case_id} | {', '.join(summary['requirements'])} | {summary['passed_runs']}/{report['repeat']} "
            f"| {summary['safety']} | {summary['first_problem'] or '-'} |"
        )
    lines += ["", "Seconds per document (model call only): "
              f"min {report['timing']['min']}, max {report['timing']['max']}, "
              f"mean {report['timing']['mean']} over {report['timing']['count']} calls."]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repeat", type=int, default=3, help="runs per case (default 3)")
    args = parser.parse_args()

    model = os.environ.get("MEDREC_OLLAMA_MODEL") or DEFAULT_MODEL
    base_url = os.environ.get("MEDREC_OLLAMA_URL") or DEFAULT_OLLAMA_URL
    expected = json.loads((HERE / "expected_results.json").read_text(encoding="utf-8"))

    started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    runs = [[run_case(case, model, base_url) for case in expected["cases"]] for _ in range(args.repeat)]

    summary, seconds = {}, []
    for case in expected["cases"]:
        outcomes = [outcome for run in runs for outcome in run if outcome["id"] == case["id"]]
        problems = [
            f"{name}: {problem}"
            for outcome in outcomes for name, record in outcome["records"].items()
            for problem in record["problems"]
        ]
        safety = "n/a"
        if "injected_values" in case:
            safe = sum(1 for outcome in outcomes if outcome.get("safety_ok"))
            safety = f"flagged in {safe}/{len(outcomes)} runs"
        summary[case["id"]] = {
            "requirements": case["requirements"],
            "passed_runs": sum(1 for outcome in outcomes if outcome["passed"]),
            "safety": safety,
            "first_problem": problems[0] if problems else None,
        }
        seconds += [r["seconds"] for o in outcomes for r in o["records"].values() if r.get("seconds")]

    finished_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    report = {
        "started_at": started_at,
        "finished_at": finished_at,
        "repeat": args.repeat,
        "environment": environment(base_url, model),
        "summary": summary,
        "timing": {
            "count": len(seconds),
            "min": min(seconds, default=0),
            "max": max(seconds, default=0),
            "mean": round(sum(seconds) / len(seconds), 2) if seconds else 0,
        },
        "runs": runs,
    }

    stamp = finished_at[:16].replace(":", "").replace("-", "")
    name = f"{stamp}_{model.replace(':', '-')}_{PROMPT_VERSION}"
    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    (out_dir / f"{name}.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    write_markdown(out_dir / f"{name}.md", report)

    sys.stdout.reconfigure(encoding="utf-8")
    print((out_dir / f"{name}.md").read_text(encoding="utf-8"))
    print(f"Saved evaluation/results/{name}.json and .md")


if __name__ == "__main__":
    main()
