"""Run a module or script with the wall clock moved, to find evaluations that mix a fixed date with "now".

An evaluation that stores data at a fixed date but reads it at the wall clock works until that date is far enough
behind (eval/memory_temporality_dev.py fell from 12/12 to 4/12 on 2026-11-12). Run an offline evaluation, or the
tests, at the real clock and well ahead of it; any difference is such a dependency:

    CLOCK_SHIFT_DAYS=400 .venv-companion/bin/python eval/clock_shift.py -m pytest -q
    CLOCK_SHIFT_DAYS=400 .venv-companion/bin/python eval/clock_shift.py -m evaluation.memory_expiration --output-root /tmp/x

Only datetime.now / utcnow / today and date.today move; time.time() does not. Reports an evaluation writes under a
shifted clock carry the shifted date in their name: write them outside eval/results.
"""
import datetime as _dt
import os
import runpy
import sys

_real_datetime, _real_date = _dt.datetime, _dt.date
_SHIFT = _dt.timedelta(days=float(os.environ.get("CLOCK_SHIFT_DAYS", "0")))


class ShiftedDatetime(_real_datetime):
    @classmethod
    def _wrap(cls, value):
        return cls(value.year, value.month, value.day, value.hour, value.minute, value.second,
                   value.microsecond, value.tzinfo, fold=value.fold)

    @classmethod
    def now(cls, tz=None):
        return cls._wrap(_real_datetime.now(tz) + _SHIFT)

    @classmethod
    def utcnow(cls):
        return cls._wrap(_real_datetime.utcnow() + _SHIFT)

    @classmethod
    def today(cls):
        return cls.now()


class ShiftedDate(_real_date):
    @classmethod
    def today(cls):
        value = _real_date.today() + _SHIFT
        return cls(value.year, value.month, value.day)


# Before anything else is imported, so every "from datetime import datetime" gets the shifted class.
_dt.datetime = ShiftedDatetime
_dt.date = ShiftedDate

if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    sys.path[0] = os.getcwd()  # as "python -m" does
    if sys.argv[1] == "-m":
        module = sys.argv[2]
        sys.argv = [module] + sys.argv[3:]
        runpy.run_module(module, run_name="__main__", alter_sys=True)
    else:
        script = sys.argv[1]
        sys.argv = sys.argv[1:]
        runpy.run_path(script, run_name="__main__")
