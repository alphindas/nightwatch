"""Run the scenarios, let NightWatch investigate each, and score the answers.

python -m evals.runner                 all scenarios with the FAKE model (free)
python -m evals.runner tx-bad-currency one scenario
python -m evals.runner --real-llm      the model chosen by LLM_PROVIDER (costs money; asks
                                       before it starts)
  --agent single|multi                 one agent or several (default: NIGHTWATCH_AGENT, or single)
  --pause-between 60                   wait this many seconds between scenarios
  --rerun-failed FOLDER                run again only what FOLDER's run could not score
"""

import argparse
import asyncio
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

from chaos.runner import check_run, run_scenario
from chaos.scenario import Scenario, load_scenarios
from nightwatch.agents.fake_llm import FakeLlm
from nightwatch.agents.llm import cost_usd, load_llm_settings, make_model
from nightwatch.agents.report import Alert, render
from nightwatch.agents.runtime import Limits
from nightwatch.agents.transcript import Transcript
from nightwatch.common.masking import mask_text
from nightwatch.common.telemetry import LocalTelemetry
from nightwatch.investigator import AGENTS, chosen_agent, run_investigation

from . import scoreboard
from .scoring import score

# More patient than the agent's own default (180 s): on 2026-12-05 two scenarios reached
# 179.9 s, and the report schema has grown since.
RATE_LIMIT_WAIT = 300


async def evaluate(scenario: Scenario, folder: Path, model, agent: str = "single") -> dict:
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
    transcript = Transcript(folder / f"{scenario.id}.transcript.jsonl")
    try:
        limits = Limits(rate_limit_wait=RATE_LIMIT_WAIT)
        result = await run_investigation(
            alert, LocalTelemetry(run.data_dir), model, limits, transcript, agent
        )
    except Exception as error:  # noqa: BLE001  e.g. the provider refused: record, carry on
        reason = mask_text(str(error))[:300]
        row["problems"] = [f"investigation crashed: {type(error).__name__}: {reason}"]
        return row

    if result.status == "rate_limited":
        # The model never got to finish, so this says nothing about how well it investigates.
        row |= {"status": result.status, "wait_seconds": result.wait_seconds}
        row["problems"] = ["rate_limited: the provider's limit stopped the investigation"]
        return row

    if result.claim_check_error:
        row["problems"] = [f"claims could not be checked: {result.claim_check_error}"]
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
        "wait_seconds": result.wait_seconds,
        "llm_calls": result.llm_calls,
        "tool_calls": result.tool_calls,
        "rejected_reports": result.rejected_reports,
        "format_retries": result.format_retries,
        "reminded": result.reminded,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "cost_usd": cost_usd(result.model, result.input_tokens, result.output_tokens),
        **score(result.report, scenario, result.unverified_claims),
        "unverified_claims": result.unverified_claims,
        "ruled_out_one": not result.alternative_problem if result.report else False,
    }
    (folder / f"{scenario.id}.md").write_text(render(alert, result))
    return row


def load_for_rerun(
    old_folder: Path, provider: str, model_name: str, agent: str = "single"
) -> tuple[dict, list]:
    """(rows to keep by id, ids to run again) from a saved run. Only what was never scored, or
    never reached because the run stopped, is run again: running a wrong answer again until it comes out right would flatter the score."""
    old = json.loads((old_folder / "results.json").read_text())
    if (old["provider"], old["model"]) != (provider, model_name):
        raise ValueError(
            f"that run used {old['provider']} {old['model']}, not {provider} {model_name}: "
            "results from two models must not be mixed"
        )
    old_agent = old.get("agent", "single")  # runs saved before there were two
    if old_agent != agent:
        raise ValueError(f"that run used the {old_agent} agent, not {agent}: do not mix them")
    kept = {row["id"]: row for row in old["scenarios"] if row["valid"]}
    # Runs saved before "planned" was recorded only know the scenarios they reached.
    planned = old.get("planned") or [row["id"] for row in old["scenarios"]]
    again = [name for name in planned if name not in kept]
    return kept, again


async def run_evals(
    scenarios: list,
    model,
    provider: str,
    folder: Path,
    pause_between: float = 0,
    old_folder: Path | None = None,
    sleep=asyncio.sleep,
    agent: str = "single",
) -> dict:
    folder.mkdir(parents=True, exist_ok=False)
    results = {
        "started": f"{datetime.now(UTC):%Y-%m-%d %H:%M} UTC",
        "provider": provider,
        "model": model.model,
        "agent": agent,
        "fake": provider == "fake",
        "scenarios": [],
    }
    results["planned"] = [s.id for s in scenarios]
    kept = {}
    if old_folder:
        kept, again = load_for_rerun(old_folder, provider, model.model, agent)
        results["rerun_of"] = old_folder.name
        results["planned"] = [*kept, *again]
        for name, row in kept.items():
            results["scenarios"].append(row)
            for saved in (f"{name}.md", f"{name}.transcript.jsonl"):
                if (old_folder / saved).exists():  # runs saved before transcripts have none
                    shutil.copy(old_folder / saved, folder)
        scenarios = [s for s in scenarios if s.id in again]
    for number, scenario in enumerate(scenarios):
        if number and pause_between:
            await sleep(pause_between)
        results["scenarios"].append(await evaluate(scenario, folder, model, agent))
        # Saved after every scenario, so a stopped run still keeps what it paid for.
        (folder / "results.json").write_text(json.dumps(results, indent=2))
        print(f"done: {scenario.id}", flush=True)
    (folder / "scoreboard.md").write_text(scoreboard.render(results))
    return results


def confirm_spending(model_name: str, scenarios: int, agent: str = "single") -> bool:
    limits = Limits()
    # Every token priced as output, the dearer kind, at today's price.
    worst = cost_usd(model_name, 0, scenarios * limits.total_tokens)
    print(f"This calls the REAL model {model_name} for {scenarios} scenario(s), {agent} agent.")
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
    parser.add_argument("--agent", choices=list(AGENTS))
    parser.add_argument("--pause-between", type=float, default=0, metavar="SECONDS")
    parser.add_argument("--rerun-failed", type=Path, metavar="FOLDER")
    arguments = parser.parse_args()
    old_folder = arguments.rerun_failed
    if old_folder and arguments.ids:
        parser.error("give scenario ids or --rerun-failed, not both")
    ids = arguments.ids
    agent = chosen_agent(arguments.agent)
    if old_folder:
        saved = json.loads((old_folder / "results.json").read_text())
        _, ids = load_for_rerun(old_folder, saved["provider"], saved["model"], agent)
        if not ids:
            raise SystemExit("Nothing in that run needs running again.")
    scenarios = load_scenarios(ids)

    if arguments.real_llm:
        settings = load_llm_settings()
        if not confirm_spending(settings.model, len(scenarios), agent):
            raise SystemExit("Stopped. Nothing was called.")
        model, provider = make_model(settings), settings.provider
    else:
        model, provider = FakeLlm(), "fake"

    folder = scoreboard.RESULTS_DIR / datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    if old_folder:
        load_for_rerun(old_folder, provider, model.model, agent)  # fail before creating anything
    results = await run_evals(
        scenarios, model, provider, folder, arguments.pause_between, old_folder, agent=agent
    )
    print()
    print(scoreboard.render(results))
    print(f"Saved in {folder}")


if __name__ == "__main__":
    asyncio.run(main())
