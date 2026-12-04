"""Run the scenarios, let NightWatch investigate each, and score the answers.

python -m evals.runner                 all scenarios with the FAKE model (free)
python -m evals.runner tx-bad-currency one scenario
python -m evals.runner --real-llm      the model chosen by LLM_PROVIDER (costs money; asks
                                       before it starts)
"""

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

from chaos.runner import check_run, run_scenario
from chaos.scenario import Scenario, load_scenarios
from nightwatch.agents.fake_llm import FakeLlm
from nightwatch.agents.llm import cost_usd, load_llm_settings, make_model
from nightwatch.agents.report import Alert, render
from nightwatch.agents.single_agent import Limits, investigate
from nightwatch.common.telemetry import LocalTelemetry

from . import scoreboard
from .scoring import score


async def evaluate(scenario: Scenario, folder: Path, model) -> dict:
    row = {
        "id": scenario.id,
        "truth": f"{scenario.truth.service}: {scenario.truth.category}",
        "valid": False,
        "problems": [],
    }
    run = await run_scenario(scenario, folder / scenario.id)
    telemetry = LocalTelemetry(run.data_dir)
    row["problems"] = await check_run(telemetry, run, scenario)
    row["hidden_lines"] = telemetry.removed_line_count
    if row["problems"]:
        return row  # the failure did not happen as written, so grading it would mean nothing

    # The agent gets the symptom and the time. Never the scenario's name or answer.
    alert = Alert(service=scenario.alert.service, summary=scenario.alert.summary, time=run.end)
    try:
        result = await investigate(alert, LocalTelemetry(run.data_dir), model)
    except Exception as error:  # noqa: BLE001  e.g. the provider refused: record, carry on
        row["problems"] = [f"investigation crashed: {type(error).__name__}: {str(error)[:300]}"]
        return row

    best = result.report.guesses[0] if result.report else None
    fix = result.report.fix if result.report else None
    row |= {
        "valid": True,
        "status": result.status,
        "guess": f"{best.service}: {best.category}" if best else "",
        "confidence": best.confidence if best else None,
        "fix": " ".join(p for p in (fix.action, fix.service, fix.revision) if p) if fix else "",
        "seconds": result.seconds,
        "llm_calls": result.llm_calls,
        "tool_calls": result.tool_calls,
        "rejected_reports": result.rejected_reports,
        "format_retries": result.format_retries,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "cost_usd": cost_usd(result.model, result.input_tokens, result.output_tokens),
        **score(result.report, scenario),
    }
    (folder / f"{scenario.id}.md").write_text(render(alert, result))
    return row


async def run_evals(scenarios: list, model, provider: str, folder: Path) -> dict:
    folder.mkdir(parents=True, exist_ok=False)
    results = {
        "started": f"{datetime.now(UTC):%Y-%m-%d %H:%M} UTC",
        "provider": provider,
        "model": model.model,
        "fake": provider == "fake",
        "scenarios": [],
    }
    for scenario in scenarios:
        results["scenarios"].append(await evaluate(scenario, folder, model))
        # Saved after every scenario, so a stopped run still keeps what it paid for.
        (folder / "results.json").write_text(json.dumps(results, indent=2))
        print(f"done: {scenario.id}", flush=True)
    (folder / "scoreboard.md").write_text(scoreboard.render(results))
    return results


def confirm_spending(model_name: str, scenarios: int) -> bool:
    limits = Limits()
    # Every token priced as output, the dearer kind, at today's price.
    worst = cost_usd(model_name, 0, scenarios * limits.total_tokens)
    print(f"This calls the REAL model {model_name} for {scenarios} scenario(s).")
    print(f"Each is capped at {limits.llm_calls} calls and {limits.total_tokens:,} tokens.")
    if worst is not None:
        print(f"Worst case, if every cap is hit with the dearest tokens: about ${worst:.2f}.")
    else:
        print("The price of this model is not known here, so no estimate is possible.")
    return input("Type yes to continue: ").strip().lower() == "yes"


async def main() -> None:
    parser = argparse.ArgumentParser(description="Score NightWatch on the chaos scenarios.")
    parser.add_argument("ids", nargs="*", help="scenario ids (default: all)")
    parser.add_argument("--real-llm", action="store_true", help="use a real model (costs money)")
    arguments = parser.parse_args()
    scenarios = load_scenarios(arguments.ids)

    if arguments.real_llm:
        settings = load_llm_settings()
        if not confirm_spending(settings.model, len(scenarios)):
            raise SystemExit("Stopped. Nothing was called.")
        model, provider = make_model(settings), settings.provider
    else:
        model, provider = FakeLlm(), "fake"

    folder = scoreboard.RESULTS_DIR / datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    results = await run_evals(scenarios, model, provider, folder)
    print()
    print(scoreboard.render(results))
    print(f"Saved in {folder}")


if __name__ == "__main__":
    asyncio.run(main())
