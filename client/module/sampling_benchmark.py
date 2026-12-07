import math
from dataclasses import dataclass
from random import Random

from abr_client import AdaptiveBondRiskClient
from financial_metrics import (
    expected_shortfall,
    expected_shortfall_weighted,
    value_at_risk,
    value_at_risk_weighted,
)
from importance_sampling import log_importance_weights, normalize_weights
from models import BondDefinition, YieldCurvePoint
from shock_distribution import build_shock_distribution


REFERENCE_BATCH_SIZE = 25_000
LOSS_TILT = 0.5
RATE_BUMP = 0.0001  # One basis point


@dataclass(frozen=True)
class RiskEstimate:
    mean_pnl: float
    var: float
    es: float


@dataclass(frozen=True)
class BenchmarkTrial:
    risk: RiskEstimate
    tail_draws: int
    effective_sample_size: float
    tail_effective_sample_size: float
    max_weight: float


@dataclass(frozen=True)
class BenchmarkResult:
    reference: RiskEstimate
    plain_trials: list[BenchmarkTrial]
    importance_trials: list[BenchmarkTrial]


def _plain_risk(losses: list[float], alpha: float) -> RiskEstimate:
    return RiskEstimate(
        mean_pnl=-math.fsum(losses) / len(losses),
        var=value_at_risk(losses, alpha),
        es=expected_shortfall(losses, alpha),
    )


def _effective_sample_size(weights: list[float]) -> float:
    largest_weight = max(weights, default=0.0)
    if largest_weight == 0.0:
        return 0.0
    scaled_weights = [weight / largest_weight for weight in weights]
    return math.fsum(scaled_weights)**2 / math.fsum(
        weight**2 for weight in scaled_weights
    )


def _loss_tilted_mean(
    client: AdaptiveBondRiskClient,
    curve: list[YieldCurvePoint],
    portfolio: list[BondDefinition],
    mean: list[float],
    covariance: list[float],
) -> list[float]:
    # Estimate the loss gradient by bumping one curve knot at a time.
    loss_gradient = []
    for index, point in enumerate(curve):
        up = curve.copy()
        down = curve.copy()
        up[index] = YieldCurvePoint(point.maturity, point.zero_rate + RATE_BUMP)
        down[index] = YieldCurvePoint(point.maturity, point.zero_rate - RATE_BUMP)
        value_up = client.value_portfolio(up, portfolio).total_value
        value_down = client.value_portfolio(down, portfolio).total_value
        loss_gradient.append((value_down - value_up) / (2 * RATE_BUMP))

    dimension = len(curve)
    covariance_times_gradient = [
        math.fsum(
            covariance[row * dimension + col] * loss_gradient[col]
            for col in range(dimension)
        )
        for row in range(dimension)
    ]
    loss_variance = math.fsum(
        gradient * step
        for gradient, step in zip(loss_gradient, covariance_times_gradient)
    )
    if not math.isfinite(loss_variance) or loss_variance <= 0.0:
        raise ValueError("The portfolio needs nonzero rate sensitivity for the loss tilt.")

    # Shift expected linearized loss by half of its standard deviation.
    scale = LOSS_TILT / math.sqrt(loss_variance)
    return [
        base + scale * step for base, step in zip(mean, covariance_times_gradient)
    ]


def run_benchmark(
    client: AdaptiveBondRiskClient,
    curve: list[YieldCurvePoint],
    portfolio: list[BondDefinition],
    *,
    num_samples: int,
    reference_samples: int,
    repeats: int,
    alpha: float,
    mean_shift: float | None,
    seed: int,
) -> BenchmarkResult:
    if num_samples < 1 or reference_samples <= num_samples:
        raise ValueError("Reference scenarios must outnumber scenarios per trial.")
    if repeats < 2:
        raise ValueError("At least two repeats are needed to measure spread.")
    if not 0.0 < alpha < 1.0:
        raise ValueError("The confidence level must be between 0 and 1 (exclusive).")
    if mean_shift is not None and not math.isfinite(mean_shift):
        raise ValueError("The proposal mean shift must be finite.")

    mean_p, covariance = build_shock_distribution(
        curve, base_vol=0.010, vol_decay=0.05, corr_length=5.0
    )
    if mean_shift is None:
        mean_q = _loss_tilted_mean(client, curve, portfolio, mean_p, covariance)
    else:
        mean_q = [mean + mean_shift for mean in mean_p]

    # Distinct seeds for reference batches and trials. Both methods in a
    # trial use the same underlying standard-normal draws.
    reference_starts = range(0, reference_samples, REFERENCE_BATCH_SIZE)
    seeds = iter(Random(seed).sample(range(2**32), len(reference_starts) + repeats))

    reference_losses = []
    for start in reference_starts:
        batch_size = min(REFERENCE_BATCH_SIZE, reference_samples - start)
        samples = client.simulate_losses(
            curve, portfolio, mean_p, covariance, batch_size, next(seeds)
        )
        reference_losses.extend(sample.loss for sample in samples)
    reference = _plain_risk(reference_losses, alpha)

    plain_trials = []
    importance_trials = []
    for trial_seed in seeds:
        plain_samples = client.simulate_losses(
            curve, portfolio, mean_p, covariance, num_samples, trial_seed
        )
        plain_losses = [sample.loss for sample in plain_samples]
        plain_tail_draws = sum(loss > reference.var for loss in plain_losses)
        plain_trials.append(
            BenchmarkTrial(
                risk=_plain_risk(plain_losses, alpha),
                tail_draws=plain_tail_draws,
                effective_sample_size=float(num_samples),
                tail_effective_sample_size=float(plain_tail_draws),
                max_weight=1.0 / num_samples,
            )
        )

        importance_samples = client.simulate_losses(
            curve, portfolio, mean_q, covariance, num_samples, trial_seed
        )
        importance_losses = [sample.loss for sample in importance_samples]
        log_weights = log_importance_weights(
            [sample.shock for sample in importance_samples],
            mean_p, covariance, mean_q, covariance,
        )
        weights = normalize_weights(log_weights)
        tail_weights = [
            weight for loss, weight in zip(importance_losses, weights)
            if loss > reference.var
        ]
        importance_trials.append(
            BenchmarkTrial(
                risk=RiskEstimate(
                    mean_pnl=-math.fsum(
                        weight * loss
                        for loss, weight in zip(importance_losses, weights)
                    ),
                    var=value_at_risk_weighted(importance_losses, weights, alpha),
                    es=expected_shortfall_weighted(importance_losses, weights, alpha),
                ),
                tail_draws=len(tail_weights),
                effective_sample_size=_effective_sample_size(weights),
                tail_effective_sample_size=_effective_sample_size(tail_weights),
                max_weight=max(weights),
            )
        )

    return BenchmarkResult(reference, plain_trials, importance_trials)
