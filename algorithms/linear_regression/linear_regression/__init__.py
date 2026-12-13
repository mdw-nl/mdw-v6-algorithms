"""Federated linear regression: ordinary least squares over arbitrary numeric columns."""

from linear_regression.entrypoints import central, compute_local_sums

__all__ = ["central", "compute_local_sums"]
