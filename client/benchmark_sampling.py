#!/usr/bin/env python3

import argparse
import math
import statistics
import sys
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parents[1]
GENERATED_MESSAGES_DIR = PROJECT_DIR / "build" / "generated" / "python"
MODULE_DIR = PROJECT_DIR / "client" / "module"


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Benchmark plain Monte Carlo against a fixed Gaussian proposal."
    )
    parser.add_argument("--address", default="tcp://127.0.0.1:5555")
    parser.add_argument(
        "--portfolio", type=Path, default=PROJECT_DIR / "data" / "demo_portfolio.csv"
    )
    parser.add_argument(
        "--curve", type=Path, default=PROJECT_DIR / "data" / "base_yield_curve.csv"
    )
    parser.add_argument(
        "--num-samples", type=int, default=10_000,
        help="Scenarios per method per repeat (default: 10000)",
    )
    parser.add_argument(
        "--reference-samples", type=int, default=250_000,
        help="Scenarios for the separate reference run under p (default: 250000)",
    )
    parser.add_argument("--repeats", type=int, default=20, help="Default: 20")
    parser.add_argument("--alpha", type=float, default=0.99, help="Default: 0.99")
    parser.add_argument(
        "--importance-mean-shift", type=float,
        help="Override the default loss tilt with a parallel rate shift (0.01 = 100 bp)",
    )
    parser.add_argument("--seed", type=int, default=0, help="Master seed (default: 0)")
    return parser.parse_args()


def format_ratio(proposal: float, plain: float) -> str:
    if plain == 0.0:
        return "n/a" if proposal == 0.0 else "∞"
    return f"{proposal / plain:.3g}x"


def format_relative_sd(sd: float, mean: float) -> str:
    return f"{sd / abs(mean):.2%}" if mean != 0.0 else "n/a"


def print_risk_row(
    name: str, reference: float, plain: list[float], importance: list[float]
) -> None:
    plain_sd = statistics.stdev(plain)
    proposal_sd = statistics.stdev(importance)
    plain_rmse = math.sqrt(statistics.mean((value - reference) ** 2 for value in plain))
    proposal_rmse = math.sqrt(
        statistics.mean((value - reference) ** 2 for value in importance)
    )
    plain_mean = statistics.mean(plain)
    proposal_mean = statistics.mean(importance)
    plain_summary = f"{plain_mean:,.2f} ± {plain_sd:,.2f}"
    proposal_summary = f"{proposal_mean:,.2f} ± {proposal_sd:,.2f}"
    print(
        f"{name:<10}{reference:>12,.2f}{plain_summary:>24}{proposal_summary:>26}"
        f"{format_relative_sd(plain_sd, plain_mean):>10}"
        f"{format_relative_sd(proposal_sd, proposal_mean):>10}"
        f"{format_ratio(proposal_sd, plain_sd):>11}"
        f"{format_ratio(proposal_rmse, plain_rmse):>13}"
    )


def main() -> int:
    args = parse_arguments()
    if not GENERATED_MESSAGES_DIR.exists():
        print("Error: build the project before running the client.", file=sys.stderr)
        return 1

    sys.path.insert(0, str(GENERATED_MESSAGES_DIR))
    sys.path.insert(0, str(MODULE_DIR))

    try:
        from abr_client import AdaptiveBondRiskClient
        from portfolio_loader import load_portfolio, load_yield_curve
        from sampling_benchmark import LOSS_TILT, run_benchmark

        if args.importance_mean_shift is None:
            proposal = f"loss tilt (+{LOSS_TILT:g} SD of linearized loss)"
        else:
            proposal = f"parallel mean shift ({args.importance_mean_shift * 10_000:+g} bp)"
        print(
            f"{args.repeats} paired repeats, {args.num_samples:,} scenarios per method "
            f"per repeat, {args.reference_samples:,} reference scenarios\n"
            f"Confidence: {args.alpha:.2%}  |  "
            f"Proposal: {proposal}  |  "
            f"Seed: {args.seed}",
            flush=True,
        )
        result = run_benchmark(
            AdaptiveBondRiskClient(args.address, timeout_ms=30_000),
            load_yield_curve(args.curve),
            load_portfolio(args.portfolio),
            num_samples=args.num_samples,
            reference_samples=args.reference_samples,
            repeats=args.repeats,
            alpha=args.alpha,
            mean_shift=args.importance_mean_shift,
            seed=args.seed,
        )

        print("\nRisk comparison under p (mean estimate ± SD across repeats)")
        print(
            f"{'Metric':<10}{'Reference':>12}{'Plain MC (p)':>24}{'Weighted IS (q)':>26}"
            f"{'Rel SD p':>10}{'Rel SD q':>10}{'SD q/p':>11}{'RMSE q/p':>13}"
        )
        print_risk_row(
            "Mean P&L", result.reference.mean_pnl,
            [trial.risk.mean_pnl for trial in result.plain_trials],
            [trial.risk.mean_pnl for trial in result.importance_trials],
        )
        print_risk_row(
            "VaR", result.reference.var,
            [trial.risk.var for trial in result.plain_trials],
            [trial.risk.var for trial in result.importance_trials],
        )
        print_risk_row(
            "ES", result.reference.es,
            [trial.risk.es for trial in result.plain_trials],
            [trial.risk.es for trial in result.importance_trials],
        )
        print("SD measures the uncertainty of one run at this scenario budget.")
        print("Relative SD is SD divided by the absolute mean estimate.")
        print("RMSE measures error against the reference. For both ratios, below 1x")
        print("favors q, above 1x favors p. The variance ratio q/p is (SD q/p)².")

        print("\nSampling diagnostics (averaged across repeats)")
        print(
            f"{'Method':<22}{'Tail draws':>12}{'ESS':>12}"
            f"{'Tail ESS':>12}{'Max weight':>14}"
        )
        for label, trials in (
            ("Plain MC (p)", result.plain_trials),
            ("Weighted IS (q)", result.importance_trials),
        ):
            tail_draws = statistics.mean(trial.tail_draws for trial in trials)
            ess = statistics.mean(trial.effective_sample_size for trial in trials)
            tail_ess = statistics.mean(trial.tail_effective_sample_size for trial in trials)
            max_weight = statistics.mean(trial.max_weight for trial in trials)
            print(
                f"{label:<22}{tail_draws:>12,.1f}{ess:>12,.1f}"
                f"{tail_ess:>12,.1f}{max_weight:>14.2%}"
            )
        print("Tail draws have losses above the reference VaR.")
        print("ESS is effective sample size.")
        return 0
    except (OSError, RuntimeError, TimeoutError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
