# AdaptiveBondRisk

AdaptiveBondRisk applies a simulation-optimization framework I developed
during my PhD in numerical radiation dosimetry to bond-portfolio tail risk.
The current C++/Python prototype prices fixed-rate bonds, simulates yield-curve
shocks, and benchmarks a fixed importance-sampling proposal. Learning to
update the proposal from earlier simulation batches is the next research step.

## Benchmark result

**At the same scenario budget, importance sampling reduced run-to-run
standard deviation by 15% for 99% Value at Risk (VaR) and 46% for 99% Expected
Shortfall** on the synthetic demo portfolio. The proposal tilts shocks toward
portfolio losses using the portfolio's rate sensitivities. Reweighting the
losses lets both methods estimate risk under the same base shock distribution.

| Metric                 | Plain Monte Carlo rel SD | Importance sampling rel SD | Change in absolute SD |
| ---------------------- | -----------------------: | -------------------------: | --------------------: |
| 99% Value at Risk      |                    0.39% |                      0.33% |                  −15% |
| 99% Expected Shortfall |                    0.44% |                      0.24% |                  −46% |
| Mean P&L               |                   46.54% |                     56.16% |                  +23% |

Each of the 20 paired runs used 100,000 fully repriced scenarios per method.
Relative standard deviation (rel SD) is the run-to-run SD divided by the
absolute mean estimate. Mean P&L is close to zero, so its relative SD is large.
With the server running, reproduce the comparison using the benchmark command
in [Build and run](#build-and-run).

## From radiation dosimetry to finance

In my PhD work, Python optimization code controlled a C++ radiation-transport
simulation through a dedicated TCP interface and learned an efficient
importance-sampling distribution from simulation results. The method is
described in the following paper.

> Leo Thomas, Miriam Schwarze, and Hans Rabus (2026)
> [“Active learning-based optimization of variance reduction of Monte Carlo
> simulations: a feasibility study for the case of nanodosimetry around a gold
> nanoparticle”](https://doi.org/10.1088/1402-4896/ae6206),
> *Physica Scripta* **101** 175008.

AdaptiveBondRisk preserves that separation of responsibilities: C++ performs
the numerical finance and Monte Carlo simulation, while Python supplies
inputs, chooses the shock distribution, and will later perform the adaptive
statistical modelling. The two processes communicate using Protocol Buffers
and ZeroMQ request/reply messaging over TCP.

## Problem statement

Let $\mathbf{z}_0$ denote the current yield curve and $V(\mathbf{z})$ the
portfolio's value under a curve $\mathbf{z}$. A **shock**
$\mathbf{s} \in \mathbb{R}^K$ perturbs the curve,
$\mathbf{z} = \mathbf{z}_0 + \mathbf{s}$, producing a **loss**

$$
L(\mathbf{s}) := V(\mathbf{z}_0) - V(\mathbf{z}_0 + \mathbf{s}).
$$

Shocks are drawn from a distribution $p$ over $\mathbb{R}^K$. Every risk
quantity this project cares about — a loss-exceedance probability, Value at
Risk, Expected Shortfall — is an expectation of some function $g$ of the
loss:

$$
\theta = \mathbb{E}_{\mathbf{s} \sim p}\big[g(L(\mathbf{s}))\big].
$$

Monte Carlo estimates $\theta$ by averaging $g(L(\mathbf{s}_i))$ over draws
$\mathbf{s}_1, \dots, \mathbf{s}_N \sim p$. The optimization this project is
building toward does not change what is being estimated — it changes *how*
those draws are chosen, aiming to reduce the estimator's variance for a
fixed sampling budget.

## Current functionality

The repository can currently:

- Read a synthetic fixed-rate bond portfolio from CSV in Python.
- Read a continuously compounded zero-rate curve from CSV.
- Send both datasets to the C++ server using Protocol Buffers.
- Generate each bond's future coupon and principal cash flows in C++.
- Interpolate zero rates and calculate discount factors.
- Return unit bond values, signed position values, discounted cash flows, and
  the total portfolio value to Python.
- Simulate a batch of correlated yield-curve shocks in C++, drawn from a
  multivariate Gaussian distribution (a mean vector and covariance matrix
  over the curve's maturities) supplied by Python, reprice the portfolio
  under every shocked curve, and return each scenario's shock and loss in a
  single exchange.
- Estimate empirical Value at Risk and Expected Shortfall in Python from
  the returned losses.
- Draw from a mean-shifted importance (proposal) distribution instead of
  the base one, reweight each scenario by the likelihood ratio between the
  two, and report importance-weighted Value at Risk and Expected Shortfall
  that remain estimates of risk under the original (base) distribution.
- Benchmark plain Monte Carlo against one fixed proposal at equal scenario
  counts across repeated trials.
- Test the C++ finance and sampling code, Python input code, and the
  complete TCP exchange (valuation and Monte Carlo simulation) through one
  CTest command.

The example inputs are in:

```text
data/base_yield_curve.csv
data/demo_portfolio.csv
```

The portfolio is synthetic and intended only to make the implementation easy
to run and inspect.

## Build and run

Create the common C++/Python environment:

```bash
conda env create -f environment.yml
conda activate abr
```

Configure and build the server and generated Protobuf bindings:

```bash
cmake -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build
```

Start the server:

```bash
./build/adaptive_bond_risk_server
```

In a second terminal, activate the same environment and request the example
portfolio valuation:

```bash
conda activate abr
python client/value_portfolio.py
```

To display every discounted cash flow as well:

```bash
python client/value_portfolio.py --show-cash-flows
```

Simulate yield-curve shocks and estimate Value at Risk and Expected
Shortfall:

```bash
python client/simulate_var.py
```

Shocks are drawn from an illustrative Gaussian distribution (volatility
decaying with maturity, correlation decaying with maturity distance) — not
calibrated to market data. Run `python client/simulate_var.py --help` for
the available parameters, including the sample count and confidence level.

To draw from a mean-shifted importance distribution instead, and report
importance-weighted risk measures:

```bash
python client/simulate_var.py --importance-mean-shift 0.01
```

Reproduce the benchmark result above with the server running:

```bash
python client/benchmark_sampling.py --num-samples 100000 --reference-samples 1000000
```

The default benchmark compares the base Gaussian $p$ with one fixed proposal
$q$ that tilts the mean toward portfolio losses and keeps the same covariance.
It uses two C++ valuations per curve maturity to estimate how the portfolio
responds to small rate changes. The tilt accounts for the covariance between
rates and raises the expected linearized loss by half a standard deviation.
The simulation then fully reprices every scenario. Both methods estimate risk
under $p$.

The reported run uses seed `0` and pairs the same underlying random draws
within each repeat. A separate one-million-scenario run under $p$ provides
reference mean P&L, VaR, and Expected Shortfall. For a quicker run, omit the
sample-count flags to use 10,000 scenarios per method per repeat and 250,000
reference scenarios. Use `--help` for the other settings or
`--importance-mean-shift 0` to check both methods with $q=p$.

For each metric, the report shows the mean estimate, the standard deviation
(SD) across repeats, and the relative SD. `SD q/p` compares the uncertainty
of a single run at the same scenario budget. `RMSE q/p` compares root mean
squared errors against the reference, which itself has Monte Carlo error.
Ratios below 1 favor the proposal and ratios above 1 favor plain Monte Carlo.
Squaring `SD q/p` gives the ratio of the two variances. The report also shows
how often draws exceed the reference VaR, effective sample size (ESS) across
all draws and within that tail, and the largest normalized weight per trial,
averaged across repeats. Tail ESS can be low even when many draws reach the
tail, if most of its weight falls on a few scenarios.
The current empirical Expected Shortfall estimator includes the full weight
of the observation at VaR, so concentrated weights can also affect the
estimated tail average.

The existing connection test remains available:

```bash
python client/test_client.py
```

Run all automated tests with:

```bash
ctest --test-dir build --output-on-failure
```

## Present modelling assumptions

The current valuation is deliberately small in scope:

- Times are expressed as year fractions from the valuation date.
- Coupon schedules contain regular periods without calendar or holiday rules.
- The time until the next coupon is supplied explicitly for every bond.
- Zero rates are continuously compounded and linearly interpolated.
- Values are dirty prices: the present value of all remaining cash flows.
- No credit risk, transaction costs, accrued-interest quotation convention, or
  market-data calibration is included yet.

These assumptions keep the first implementation transparent. The code and
tests make them explicit so that more realistic conventions can be introduced
incrementally.

## Intended direction

Yield-curve shocks are currently drawn from a multivariate Gaussian
distribution over the curve's maturities, with Value at Risk and Expected
Shortfall estimated empirically from the resulting losses. Importance
sampling uses a fixed mean shift based on the portfolio's rate sensitivities.
The benchmark measures its effect on the precision of the risk estimates at
the same scenario budget.

The central research step is to refine the proposal adaptively from prior
simulation batches. This is the direct analogue of the importance-sampling
method from the PhD work. The adaptive method will be compared with plain Monte
Carlo, the fixed proposal, and classical stratified allocation. Market model
extensions include a heavier-tailed multivariate Student's *t* distribution
and calibration to historical yield curves.

## Development approach

Alongside the project's primary aim of developing part of my PhD work into a
financial application, I am using it to explore agentic AI-assisted software
development workflows. AI agents support implementation, testing,
documentation, and code review. I remain responsible for the architecture,
financial-modelling assumptions, validation, and final technical decisions.
