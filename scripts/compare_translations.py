"""Compare configured models on approved, labeled documents without logging their contents."""

import argparse
from collections import Counter
from io import BytesIO
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
import time

from docx import Document
from dotenv import load_dotenv
from openai import OpenAIError

import main as engine
from apps.api.app.quality import field, normalized, observed_fields, verification_regions
from apps.api.app.storage import validate_word


def score(data, case):
    validate_word(data)
    paragraphs = Document(BytesIO(data)).element.body.xpath(".//w:p")
    body = "\n".join(normalized("".join(node.text or "" for node in paragraph.xpath(".//w:r/w:t")))
                     for paragraph in paragraphs)
    highlighted = []
    for paragraph in paragraphs:
        current = ""
        for run in paragraph.xpath(".//w:r"):
            if run.xpath('./w:rPr/w:highlight[@w:val="yellow"]'):
                current += "".join(node.text or "" for node in run.xpath("./w:t"))
            else:
                highlighted.append(normalized(current))
                current = ""
        highlighted.append(normalized(current))
    observed = observed_fields(data)
    fields = [field(value) for value in case.get("fields", [])]
    required = case.get("required_text", [])
    uncertain = case.get("highlighted", [])
    return {
        "critical_fields": (sum(observed[value] == count for value, count in Counter(fields).items()), len(set(fields))),
        "required_text": (sum(normalized(value) in body for value in required), len(required)),
        "highlighted": (sum(any(normalized(value) in span for span in highlighted) for value in uncertain), len(uncertain)),
    }


def evaluate(cases, model, verification, rates=None, container_cost=0):
    totals, checks, correct = Counter(), Counter(), Counter()
    durations = []
    costs = []
    accepted = failed = 0
    for case, source in cases:
        costs_for_case = []

        def usage(_operation, actual_model, tokens, _duration):
            if tokens is None:
                costs_for_case.append(None)
                return
            cached = getattr(getattr(tokens, "input_tokens_details", None), "cached_tokens", 0) or 0
            reasoning = getattr(getattr(tokens, "output_tokens_details", None), "reasoning_tokens", 0) or 0
            totals.update(input=tokens.input_tokens, output=tokens.output_tokens, cached=cached, reasoning=reasoning)
            if rates is not None and actual_model in rates and tokens.input_tokens <= 272_000:
                input_rate, cached_rate, output_rate = rates[actual_model]
                costs_for_case.append(((tokens.input_tokens - cached) * input_rate + cached * cached_rate
                                       + tokens.output_tokens * output_rate) / 1_000_000)
            else:
                costs_for_case.append(None)

        started = time.monotonic()
        try:
            with TemporaryDirectory() as folder:
                output = Path(folder) / "translation.docx"
                engine.run(argparse.Namespace(source=source, output=output, model=model, verify=verification != "off",
                                              overwrite=False, keep_remote=False), progress=lambda _stage: None,
                           report_usage=usage, verification_plan=verification_regions if verification == "targeted" else None)
                scores = score(output.read_bytes(), case)
                for name, (passed, count) in scores.items():
                    correct[name] += passed
                    checks[name] += count
                accepted += all(passed == count for passed, count in scores.values())
        except (OpenAIError, OSError, RuntimeError, ValueError):
            failed += 1
        finally:
            durations.append(time.monotonic() - started)
            costs.append(container_cost + sum(costs_for_case) if costs_for_case and None not in costs_for_case else None)
    result = {"model": model, "documents": len(cases), "accepted": accepted, "failed": failed,
              "tokens": dict(totals), "median_seconds": round(median(durations), 2),
              "checks": {name: {"correct": correct[name], "total": count} for name, count in checks.items()}}
    if rates is not None and accepted and None not in costs:
        result["estimated_cost_per_accepted_document_usd"] = round(sum(costs) / accepted, 6)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--live", action="store_true", help="Allow paid model requests with the manifest's documents")
    parser.add_argument("--model", action="append", required=True)
    parser.add_argument("--verification", choices=("off", "full", "targeted"), default="off")
    parser.add_argument("--rates", type=Path, help="JSON object of model IDs to standard input, cached input and output USD rates per million tokens")
    parser.add_argument("--container-cost", type=float, default=0, help="Estimated USD container charge per document")
    args = parser.parse_args()
    if not args.live:
        parser.error("A paid run requires --live and an approved corpus")
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        cases = [(case, args.manifest.parent / case["source"]) for case in manifest["cases"]]
        if not cases or any(not source.is_file() or not any(case.get(key) for key in ("fields", "required_text", "highlighted"))
                            for case, source in cases):
            parser.error("Every case needs an accessible source and at least one expected check")
        if any(not field(value) for case, _ in cases for value in case.get("fields", [])):
            parser.error("Critical fields must use a supported label and exact value")
        rates = json.loads(args.rates.read_text(encoding="utf-8")) if args.rates else None
        if args.container_cost < 0 or (rates is not None and any(len(row) != 3 or min(row) < 0 for row in rates.values())):
            parser.error("Rates and container cost must be nonnegative")
    except (OSError, TypeError, KeyError, ValueError, AttributeError):
        parser.error("Invalid manifest or rates file")
    load_dotenv(engine.ROOT / ".env", override=False)
    results = [evaluate(cases, model, args.verification, rates, args.container_cost) for model in args.model]
    print(json.dumps(results, indent=2))
    return int(any(result["failed"] for result in results))


if __name__ == "__main__":
    raise SystemExit(main())
