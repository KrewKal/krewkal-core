from harbor.ledger.report import trial_balance


def test_trial_balance_matches_golden(entries, fixtures_dir):
    assert trial_balance(entries) == (fixtures_dir / "trial_balance.txt").read_text()
