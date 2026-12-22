import numpy as np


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

    import pymc as pm

    # Calculate data-dependent prior scales.
    mean_consumption = float(np.mean(consumption))
    std_consumption = float(np.std(consumption))
    std_cdd = float(np.std(cdd))

    alpha_scale = max(
        mean_consumption,
        2 * std_consumption,
        1.0,
    )

    beta_scale = (
        max(2 * std_consumption / std_cdd, 1.0)
        if std_cdd > 0
        else 1.0
    )

    sigma_scale = max(
        std_consumption,
        1.0,
    )

    with pm.Model() as model:

        alpha = pm.TruncatedNormal(
            "alpha",
            mu=mean_consumption,
            sigma=alpha_scale,
            lower=0,
        )

        beta = pm.HalfNormal(
            "beta",
            sigma=beta_scale,
        )

        sigma = pm.HalfNormal(
            "sigma",
            sigma=sigma_scale,
        )

        mu = alpha + beta * cdd

        pm.Normal(
            "observed_consumption",
            mu=mu,
            sigma=sigma,
            observed=consumption,
        )

        trace = pm.sample(
            draws=draws,
            tune=tune,
            chains=4,
            cores=1,
            target_accept=0.95,
            random_seed=42,
            progressbar=False,
        )

    return model, trace
