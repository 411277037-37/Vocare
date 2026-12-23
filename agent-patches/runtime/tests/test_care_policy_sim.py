"""The policy simulation is reproducible and fair: same seed, same results; every policy meets the same situations."""
from eval.care_policy_sim import PROFILES, expected_reward, run


def _without_timing(steps):
    return [{k: v for k, v in step.items() if k != 'latency_ms'} for step in steps]


def test_the_same_seed_gives_the_same_run():
    first, second = run('context', 'linucb', 7), run('context', 'linucb', 7)
    assert _without_timing(first['steps']) == _without_timing(second['steps'])


def test_every_policy_meets_the_same_situations():
    situations = {policy: [step['situation'] for step in run('walk', policy, 3)['steps']]
                  for policy in ('random', 'rule', 'ucb', 'linucb')}
    assert len({tuple(value) for value in situations.values()}) == 1 and len(situations['random']) == 1000


def test_the_guardrails_leave_no_cooldown_violation():
    for profile in ('refuser', 'reversal'):
        assert not any(step['violation'] for step in run(profile, 'linucb', 2)['steps'])


def test_the_replies_do_not_come_from_any_policy_score():
    profile = PROFILES['music']
    from eval.care_policy_sim import State
    from datetime import datetime, timezone
    state = State(datetime(2026, 1, 5, 9, tzinfo=timezone.utc), 0.0, False, False, False, False, 0.5, 0)
    assert expected_reward(profile, state, 'music_suggestion') > expected_reward(profile, state, 'walk_suggestion')
