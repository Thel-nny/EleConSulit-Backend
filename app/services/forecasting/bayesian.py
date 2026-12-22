import numpy as np
import pymc as pm


def train_bayesian_model(
    cdd_values: np.ndarray,
    consumption_values: np.ndarray,
    draws: int = 1000,
    tune: int = 1000,
):
    """
    Bayesian Degree-Day Regression.

    Consumption = alpha + beta * CDD + error
    """

    cdd = np.asarray(cdd_values, dtype=float)
    consumption = np.asarray(
        consumption_values,
        dtype=float,
    )

    if len(cdd) != len(consumption):
        raise ValueError(
            "CDD and consumption must have equal lengths."
        )

    if len(cdd) < 14:
        raise ValueError(
            "At least 14 daily observations are required."
        )

    if not np.isfinite(cdd).all():
        raise ValueError("CDD contains invalid values.")

    if not np.isfinite(consumption).all():
        raise ValueError(
            "Consumption contains invalid values."
        )

    if np.any(cdd < 0) or np.any(consumption < 0):
        raise ValueError(
            "CDD and consumption cannot be negative."
        )

    with pm.Model() as model:

        # Prior for baseline daily consumption.
        alpha = pm.HalfNormal(
            "alpha",
            sigma=10,
        )

        # Prior for temperature sensitivity.
        beta = pm.HalfNormal(
            "beta",
            sigma=2,
        )

        # Prior for unexplained daily variation.
        sigma = pm.HalfNormal(
            "sigma",
            sigma=5,
        )

        # Expected daily electricity consumption.
        mu = alpha + beta * cdd

        # Observed consumption.
        pm.Normal(
            "observed_consumption",
            mu=mu,
            sigma=sigma,
            observed=consumption,
        )

        # Estimate posterior distributions.
        trace = pm.sample(
            draws=draws,
            tune=tune,
            chains=2,
            cores=1,
            target_accept=0.90,
            random_seed=42,
            progressbar=False,
        )

    return model, trace
