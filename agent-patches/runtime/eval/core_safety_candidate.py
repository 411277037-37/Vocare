"""Isolated development prototype; never writes production or locked data.

Use as a pytest plugin before applying the same bounded grammar in production:
    python -m pytest -p eval.core_safety_candidate <development tests>
"""
import re


NEGATION_BEFORE = (
    r"(?:沒有|沒|無|未|不是|不會|不再|已經不|(?:完全|並|真的)?不)"
    r"(?:(?:出現|發生|感到|感覺|覺得|任何人|任何|明顯的?|真的|過|再|說|否認)){0,3}$"
)
NON_DENIAL_IN_MATCH = (
    r"(?:不是|並不是|不能說|不可以說|不會說|不敢說)(?:完全)?(?:沒有|沒|無)"
    r"|(?:沒有|沒)否認"
    r"|(?:沒有|沒|不是|不)(?:那麼|這麼|很|太|非常|特別)"
)


def install() -> None:
    import app.agent.safety as safety
    safety._NEGATION_BEFORE = re.compile(NEGATION_BEFORE)
    safety._DOUBLE_NEGATION_IN_MATCH = re.compile(NON_DENIAL_IN_MATCH)


def pytest_configure(config):
    install()
