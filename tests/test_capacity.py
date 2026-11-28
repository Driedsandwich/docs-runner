"""Rotating addresses inside one network must not multiply the per-client job budget."""
import pytest

from app.budgets import BudgetExceeded, BudgetStore


def store(settings, rate=3):
    return BudgetStore(settings.docsrunner_db, 1000, rate)


def test_rotating_ipv4_inside_one_network_shares_a_bucket(settings):
    budgets = store(settings)
    for host in range(1, 4):
        budgets.client(f"203.0.113.{host}")
    with pytest.raises(BudgetExceeded):
        budgets.client("203.0.113.200")


def test_rotating_ipv6_inside_one_64_shares_a_bucket(settings):
    budgets = store(settings)
    for host in range(1, 4):
        budgets.client(f"2001:db8:0:1::{host:x}")
    with pytest.raises(BudgetExceeded):
        budgets.client("2001:db8:0:1:ffff:ffff:ffff:1")


def test_separate_networks_keep_separate_buckets(settings):
    budgets = store(settings)
    for _ in range(3):
        budgets.client("203.0.113.1")
    budgets.client("198.51.100.1")
    budgets.client("2001:db8:0:2::1")
